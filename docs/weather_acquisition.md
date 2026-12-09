# Regional GFS acquisition

Historical weather for a DK1 day-ahead origin is read from the chunked NOAA GFS operational forecast archive published by [dynamical.org](https://dynamical.org/catalog/noaa-gfs-forecast/). The package is `dk1_power.weather_data`. It does not open the Energinet warehouse and it does not estimate generation.

The catalog and Icechunk repository are resolved by `dynamical-catalog`. The asset URL is not hardcoded. Each stored run records the dataset version parsed from the repository prefix, the Icechunk snapshot id, and that snapshot's `flushed_at` time. Those three values are archive identity. They are not the original NOAA publication time.

## Delivery window and grid

Local delivery dates are inclusive:

- Start: 2 May 2021. The first 00:00 UTC cycle in this archive is 1 May 2021.
- End: 7 December 2026.

This inclusive end is different from `dk1 ingest`, whose end date is exclusive.

The stored region is the full 0.25° box, not a set of asset points:

- Latitude 54.50–58.00 N, 15 points, north to south.
- Longitude 7.50–11.75 E, 18 points.
- 270 cells.

Ten native variables are kept, with leads 0 through 48 on the primary cycle:

- Instantaneous wind components at 10, 80 and 100 m, in m/s.
- Instantaneous 2 m temperature, in °C, as stored by the catalog.
- Instantaneous surface pressure, in Pa.
- Downward shortwave at the surface, in W/m², a running average.
- Total cloud cover, in percent, a running average over the same style of window.

Derived fields, stored beside the native values, are wind speed at 10, 80 and 100 m, and an hourly shortwave mean. Geographic averages are not taken.

## Which cycle is eligible

The forecast origin is 11:00 Europe/Copenhagen on D-1, from `dk1_power.forecasting.origin`. Noon local time on that day remains the gate. In daylight time the origin is 09:00 UTC. In standard time it is 10:00 UTC.

The primary cycle is 00:00 UTC on D-1, leads 0–48. The fallback is 12:00 UTC on D-2, leads 0–60. Lead 59 is the end of the hourly radiation interval for the last hour of an autumn delivery day when the cycle is the D-2 12:00 UTC run. Lead 58 is the spring equivalent. A 06:00 or 12:00 UTC cycle on D-1 is not eligible: the 12:00 UTC cycle is initialised at or after the origin, and there is no reconstructed availability rule for 06:00 UTC.

An unavailable cycle is a gap. The pipeline does not substitute realised weather, a later cycle, or an interpolated hour.

## Reconstructed availability

The verified track stays empty. No original dissemination receipt is stored.

The reconstructed rule is explicit and conservative:

- A 00:00 UTC cycle is treated as eligible at 08:00 UTC on the initialisation date. Evidence id: `reconstructed_gfs_00utc_leads_0_to_48_available_by_08:00_utc`.
- A 12:00 UTC fallback cycle is treated as eligible at 20:00 UTC on the initialisation date. Evidence id: `reconstructed_gfs_12utc_d_minus_2_leads_0_to_60_available_by_20:00_utc`.

08:00 UTC is later than one measured object-storage time (the 12 November 2024 00:00 UTC f024 object was last modified at 03:44 UTC, and the f048 index at 03:50 UTC) and earlier than both the 09:00 UTC daylight origin and the 10:00 UTC standard-time origin. That object time is not a dissemination receipt, and it is not copied onto other days. The daylight margin is one hour. A cycle that is known to have been later than the origin must be passed as a delay. The run is then rejected, and the older fallback is used when that fallback is itself eligible. If both are rejected, the day is `no_eligible_run`.

`published_at_utc` is empty on every weather row. `batch_started_at_utc` is when this ingest process started the batch. `retrieved_at_utc` is when that individual forecast run finished downloading. `archive_written_at_utc` is the Icechunk snapshot `flushed_at`. None of those three clocks is a historical publication time. Using any of them as the eligibility time would mark a 2024 origin with a later archive write, and the forecasting as-of rule would reject it as a future vintage. The availability probe is an `InformationRecord` with definition `gfs_regional_availability_probe`. A verified query returns `track_not_allowed`.

## Radiation

The catalog's shortwave and cloud values are averages over the previous 1–6 hours, reset on the 6-hour forecast steps. Lead 0 has no window and is missing. That missing lead is stored as missing. It is not filled with zero.

The hourly mean ending at lead `h` is `A(h)` when the native window is one hour, and `A(h) * d - A(h-1) * (d-1)` otherwise. `d` is the window length. Negative values produced by bit rounding are kept. A later hour that depends on a missing native value stays missing. Nothing is interpolated.

Settlement hours are labelled by their start. The hourly mean whose interval starts at `T` is the value recovered at the lead whose valid time is `T` plus one hour. Joining the native valid time to the settlement start would shift radiation by one hour. `series_on_delivery_hours` aligns instantaneous variables on `valid_time_utc` and the hourly shortwave on `shortwave_hourly_interval_start_utc`. Asking it to align a running average raises an error. Native windows are on `native_intervals`.

## Known incomplete cycles

The dynamical.org validation report (generation 15 August 2026, rechecked 18 August 2026, dataset v0.2.7) names four incomplete initialisations, about 0.05% of the archive, because NOAA byte-index offsets do not match the GRIB files:

- 2022-11-29 12:00 UTC
- 2022-11-29 18:00 UTC
- 2022-11-30 00:00 UTC
- 2022-11-30 06:00 UTC

2022-11-30 00:00 UTC is the primary cycle for delivery on 1 December 2022. The 12:00 UTC fallback on 29 November 2022 is also in this list. The pipeline still reads the cycle. Hours the archive leaves missing stay missing. A missing hour is not taken from another cycle. This is a source gap, not a delay past the origin, so the default delay table is empty.

## Storage and the query interface

The default root is `data/weather/`. It is gitignored apart from `.gitkeep`, in the same additive form used for `data/raw`, `data/processed` and `data/warehouse`. Other data trees keep their own ignore rules. `--output`, `--temp` and `--cache` are global arguments and must come before the subcommand. On Windows those three paths should be on `E:`. The command sets `TMP`, `TEMP`, `TMPDIR`, `tempfile.tempdir` and `XDG_CACHE_HOME` from the configured directories before it reads the archive, including when the flags are omitted and the defaults `output/tmp` and `output/cache` are used. Parquet partials are created under `--temp`, not beside the final file and not on `C:`. Publication is `os.replace`. The writer does not `os.fsync` a read-only file descriptor, which Windows rejects with `EINVAL`.

One Zstandard Parquet file holds one initialisation (`runs/<YYYYMMDDTHHMMZ>/regional.parquet`), with a sidecar `regional.meta.json` and a single index at `index/runs.parquet`. Cells and hours are rows. A batch manifest under `manifests/` records the snapshot id, the version, the archive write time, the Icechunk payload, the separate network-byte count when the host exposes it, and each action. The forecast arrays are opened from `readonly_session(snapshot_id=...)` for that same recorded snapshot. A session whose snapshot id disagrees is refused. Files are written to a partial under `--temp` and published with `os.replace`. A failure deletes the partial. The next start deletes leftover partials under both the run tree and `--temp`. A checksummed Parquet whose index row was lost is adopted from the sidecar and is not downloaded again. A checksum mismatch raises `ChecksumError` and does not silently replace the file. `--refresh` rewrites a completed run.

`coverage` separates a checksum-verified stored run from a fully usable delivery day. A usable day has the planned initialisation and role, every planned lead, the native variables, a finite 2 m temperature on every settlement hour, and lead-0 shortwave still missing. A known incomplete cycle can be stored and checksummed and is still not usable. A missing hour stays missing. Two stored runs for one delivery date, or a stored role that is not the planned role, are not usable. A checksum failure is reported for that day and does not abort the coverage report.

`dk1_power.weather_data.query` reads:

- one initialisation, `load_run_table`
- one delivery day, `load_delivery_table` and `run_for_delivery`
- one variable on settlement hours, `series_on_delivery_hours`
- a native running-average window, `native_intervals`

A latitude and longitude within 0.125° of a grid point select that cell. Omitting them averages the cells that remain after the filter. The average is a convenience for a point query that matched more than one row. It is not a generation weight.

## Transfer budget, retries, stop and resume

`ingest` requires `--transfer-budget-mb`. The budget is the Icechunk payload: the bytes in each buffer the store returns. It is not the TLS or interface total. `payload_bytes` and `bytes_transferred` are that payload. `network_bytes` is the change in non-loopback receive bytes on hosts that expose `/proc/net/dev`, and null on Windows. The budget is not enforced on the interface counter. The remaining payload budget is recalculated before every retry, and a failed request's bytes stay in the spent total. A request whose cost exceeds the remaining budget is not issued. Between variables, the reader checks the payload spent so far against the budget for that attempt. Exit code 3 means the window was not finished because of the budget. Exit code 4 means a run failed after the bounded retries. Exit code 2 is a usage or planning error. Exit code 0 can still include days with no eligible cycle; those days are listed as missing in the manifest.

Retries use bounded exponential backoff, four attempts by default. Budget errors, missing runs and schema errors are not retried. Progress is one line on stderr after every run, flushed immediately. It contains the run index, the delivery date, the status, cumulative payload megabytes, network megabytes or `na`, the remaining budget, elapsed seconds and the stored file size. The JSON summary stays on stdout.

Stopping is safe. End the process, or let a budget stop it. Completed runs stay published. The next `ingest` with the same dates skips a run whose index checksum matches the file. Raise the budget, or repeat the command, to continue. Do not delete `runs/` or `index/runs.parquet` unless the intention is to download those days again. To replace one stored run, pass `--refresh` for a date range that includes it.

Do not download the full history inside a short-lived agent. The estimate below is for the Windows machine.

## Full-history estimate

There are 2,046 inclusive delivery days from 2 May 2021 through 7 December 2026. Seven measured 00:00 UTC tile reads in December 2026 transferred about 21.4 MB each. At that rate the primary-cycle history is about 43.8 GB of transfer. The uncompressed ten native fields, 49 leads and 270 cells, are 529,200 bytes per run and about 1.08 GB for the history before Parquet compression, wind speed and the hourly shortwave. The stored Parquet is larger than the native arrays because it repeats coordinates and interval timestamps; scale the measured one-day Parquet size in the handoff by 2,046. The fallback cycle reads a longer lead axis. When a day uses the fallback, expect a similar transfer if the leads stay inside the 105-hour spatial chunk, and a larger file.

These are estimates from the measured tile reads. They are not a quote from the archive.

The production-pipeline smoke on 9 December 2026, delivery date 13 November 2024, 00:00 UTC cycle, read snapshot `8RS3F0A0K6CBS72KASJ0` of dataset version `v0.2.7`. Icechunk returned 21,435,325 payload bytes. The interface counter moved by 26,565,303 bytes. The regional Parquet file was 356,622 bytes. At that file size, 2,046 days would be about 0.73 GB. Horns Rev (55.50 N, 7.75 E) at lead 24 was wind component u = 4.375 m/s, 2 m temperature = 10.9375 °C, and a shortwave average of 0 W/m². Lead 0 shortwave was missing on all 270 cells. 549 hourly shortwave values in the file were negative and were stored unchanged. The archive snapshot was written at 2026-12-08 23:16:24.078524 UTC, which is 9 December 2026 00:16 CET. The reconstructed eligibility of that cycle remains 2024-11-12 08:00 UTC. `published_at_utc` was empty.

## Commands

Planning does not open the archive.

Windows, with the project and the weather tree on `E:`:

```bat
uv sync --locked --all-groups
uv run --locked python -m dk1_power.weather_data --output E:\dk1-weather --temp E:\dk1-weather\tmp --cache E:\dk1-weather\cache plan --start 2021-05-02 --end 2026-12-07
uv run --locked python -m dk1_power.weather_data --output E:\dk1-weather --temp E:\dk1-weather\tmp --cache E:\dk1-weather\cache ingest --start 2024-11-13 --end 2024-11-13 --transfer-budget-mb 50
uv run --locked python -m dk1_power.weather_data --output E:\dk1-weather --temp E:\dk1-weather\tmp --cache E:\dk1-weather\cache coverage --start 2021-05-02 --end 2026-12-07
uv run --locked python -m dk1_power.weather_data --output E:\dk1-weather --temp E:\dk1-weather\tmp --cache E:\dk1-weather\cache query --delivery-date 2024-11-13 --variable temperature_2m --latitude 55.5 --longitude 7.75
```

A known delay is `--delay 2024-11-12T00:00:00+00:00,2024-11-12T12:00:00+00:00`. The two instants are the initialisation and the time the cycle should be treated as available.

Continue a stopped history by repeating `ingest` with the full start and end. Completed checksummed runs are skipped.

```bat
uv run --locked python -m dk1_power.weather_data --output E:\dk1-weather --temp E:\dk1-weather\tmp --cache E:\dk1-weather\cache ingest --start 2021-05-02 --end 2026-12-07 --transfer-budget-mb 50000
```

Offline checks:

```bat
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
git diff --check
```

The live one-day check is `uv run --locked pytest -q -m live tests/live/test_weather_smoke.py`. It is not part of `pytest -q`.
