# Historical ingestion on a local Windows machine

Finish the DK1 history with the existing `dk1 ingest` command. No agent needs to stay running. The weekly Cloud Agent driver is stopped and must not be restarted.

`DK1_CHUNK_DAYS` and `--chunk-days` set how many Danish local days go into one API request. The default remains 7. The maximum is 366, one local year including a leap day. `DK1_PAGE_LIMIT` is the existing page size. A year of hourly DK1 data is 8,760 or 8,784 rows. A quarter of quarter-hour prices is about 8,600–8,800 rows. Both fit in one page when `DK1_PAGE_LIMIT` is 10000.

On 7 December 2026 one live check requested Elspot prices for local 1 July–1 October 2020 with `--chunk-days 92` and `DK1_PAGE_LIMIT=10000`. The API returned HTTP 200, 2,208 rows, one page, and the window was promoted with coverage validated. That request was not repeated.

A longer command is still split into chunks of `--chunk-days`. Keep each command’s own window no longer than its chunk, so a year or a quarter is one dataset call. If that call returns HTTP 429, nothing from it is promoted. Earlier promoted batches stay. HTTP 429 still stops the client when `Retry-After` exceeds its 90-second budget. The script below waits the full stated delay plus 10 seconds, then retries that same window at most six times.

Elspot skips a window only when every required hour in that exact window is already stored. Settlement and day-ahead prices are downloaded again if the same window is requested. The script records promoted windows and does not request them again.

## Already stored

| Dataset | Danish local window |
| --- | --- |
| ProductionConsumptionSettlement | 30 December 2019–1 January 2021, and 15–16 June 2024 |
| Elspotprices | 1 January–1 October 2020, and 15–16 June 2024 |
| DayAheadPrices | 1–3 October 2025, 192 quarters |

Do not request local 2020 settlement. The next settlement year starts at 2021-01-01. The next Elspot window starts at 2020-10-01. The next day-ahead window starts at 2025-10-03. Settlement metadata on 7 December 2026 had `dataTo` 2026-11-28. Day-ahead metadata had `dataTo` 2026-12-08 23:45 Danish time. Read metadata once before the last partial window and set the exclusive end to the day after the last published local day.

## Restore, or continue from this machine

The zip extracts to `data/raw`. `dk1 rebuild` loads snapshots whose status is `complete` or `partial` and whose promotion status is not `failed`. It does not use the network.

```powershell
Expand-Archive -Path .\dk1-retrieved-snapshots-2026-12-07.zip -DestinationPath . -Force
uv sync --locked --all-groups
uv run --locked dk1 rebuild
uv run --locked dk1 validate
```

`validate` should print `blocking_errors: 0`. After this restore and before any further download the row counts are the pre-quarter warehouse plus the 2,208 Elspot rows from 1 July–1 October 2020 if that batch is in the zip: `elspot_hour` 6,599. `settlement_hour` remains 8,856. `dayahead_quarter` remains 192.

## Resumable collection

Save this as `collect-dk1.ps1` in the repository root, or paste it into a PowerShell window there.

```powershell
$ErrorActionPreference = "Stop"
Set-Location -Path (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path "pyproject.toml")) {
    throw "Run this script from the repository root."
}

$env:DK1_PAGE_LIMIT = "10000"
$env:DK1_MIN_INTERVAL_SECONDS = "3"
$statePath = Join-Path (Get-Location) "data\ingestion-progress.txt"
New-Item -ItemType Directory -Force -Path (Split-Path $statePath) | Out-Null
if (-not (Test-Path $statePath)) { New-Item -ItemType File -Path $statePath | Out-Null }
$done = [System.Collections.Generic.HashSet[string]]::new(
    [string[]](Get-Content $statePath | Where-Object { $_.Trim() -ne "" })
)

function Invoke-Dk1Window {
    param(
        [Parameter(Mandatory = $true)][string]$Dataset,
        [Parameter(Mandatory = $true)][string]$Start,
        [Parameter(Mandatory = $true)][string]$End,
        [Parameter(Mandatory = $true)][int]$ChunkDays
    )
    $key = "$Dataset|$Start|$End"
    if ($done.Contains($key)) {
        Write-Host "SKIP $key"
        return
    }
    for ($try = 1; $try -le 6; $try++) {
        $output = & uv run --locked dk1 ingest --dataset $Dataset --start $Start --end $End --chunk-days $ChunkDays 2>&1 | Out-String
        Write-Host $output
        $code = $LASTEXITCODE
        if ($code -eq 0 -or $code -eq 5) {
            Add-Content -Path $statePath -Value $key
            [void]$done.Add($key)
            return
        }
        if ($code -ne 3) { throw "dk1 ingest $key exited $code" }
        $match = [regex]::Match($output, "Retry-After ([0-9.]+)")
        if (-not $match.Success) { throw "HTTP 429 without Retry-After for $key" }
        $seconds = [math]::Ceiling([double]$match.Groups[1].Value) + 10
        Write-Host "HTTP 429. Waiting the full Retry-After plus 10 seconds ($seconds s). Attempt $try of $key."
        Start-Sleep -Seconds $seconds
    }
    throw "Stopped after 6 attempts on $key. Run the script again. Completed windows are not requested again."
}

# Hourly series: one local year per command, except windows that would repeat stored days.
# Elspot 2020 H1 and Q3 are stored. Q4 is the remainder of 2020.
Invoke-Dk1Window -Dataset Elspotprices -Start 2020-10-01 -End 2021-01-01 -ChunkDays 92
foreach ($year in 2021, 2022, 2023) {
    Invoke-Dk1Window -Dataset Elspotprices -Start "$year-01-01" -End "$($year + 1)-01-01" -ChunkDays 366
}
# 15 June 2024 is already stored. Split that year so the day is not downloaded again.
Invoke-Dk1Window -Dataset Elspotprices -Start 2024-01-01 -End 2024-06-15 -ChunkDays 366
Invoke-Dk1Window -Dataset Elspotprices -Start 2024-06-16 -End 2025-01-01 -ChunkDays 366
Invoke-Dk1Window -Dataset Elspotprices -Start 2025-01-01 -End 2025-10-01 -ChunkDays 366

# Settlement 2020 is stored. Split 2024 around 15 June.
foreach ($year in 2021, 2022, 2023) {
    Invoke-Dk1Window -Dataset ProductionConsumptionSettlement -Start "$year-01-01" -End "$($year + 1)-01-01" -ChunkDays 366
}
Invoke-Dk1Window -Dataset ProductionConsumptionSettlement -Start 2024-01-01 -End 2024-06-15 -ChunkDays 366
Invoke-Dk1Window -Dataset ProductionConsumptionSettlement -Start 2024-06-16 -End 2025-01-01 -ChunkDays 366
Invoke-Dk1Window -Dataset ProductionConsumptionSettlement -Start 2025-01-01 -End 2026-01-01 -ChunkDays 366
# Replace the end date after one metadata read if a later settlement day has been published.
Invoke-Dk1Window -Dataset ProductionConsumptionSettlement -Start 2026-01-01 -End 2026-11-29 -ChunkDays 366

# Quarter-hour prices. 1–2 October 2025 are stored. Each block is one quarter or less.
Invoke-Dk1Window -Dataset DayAheadPrices -Start 2025-10-03 -End 2026-01-01 -ChunkDays 92
Invoke-Dk1Window -Dataset DayAheadPrices -Start 2026-01-01 -End 2026-04-01 -ChunkDays 92
Invoke-Dk1Window -Dataset DayAheadPrices -Start 2026-04-01 -End 2026-07-01 -ChunkDays 92
Invoke-Dk1Window -Dataset DayAheadPrices -Start 2026-07-01 -End 2026-10-01 -ChunkDays 92
# Replace the end date after one metadata read if a later delivery day has been published.
Invoke-Dk1Window -Dataset DayAheadPrices -Start 2026-10-01 -End 2026-12-09 -ChunkDays 92

uv run --locked dk1 transform
uv run --locked dk1 validate
uv run --locked python research/run_all.py
```

Exit code 0 means the window was promoted, or an Elspot window was already complete. Exit code 5 means required historical hours were missing and the valid rows were still promoted as partial. Exit code 3 waits out `Retry-After`. Exit code 4 is a permanent HTTP, JSON, or schema failure. Exit code 2 is a usage error. The script stops on 2 and 4.

`data\ingestion-progress.txt` is the resume list. It is local state. Do not commit it. Do not commit `data\raw` or `data\warehouse`.

After a stop, run the script again. Completed keys are skipped. A window that received HTTP 429 was not written to the list, so it is tried again after the previous wait has already been honoured.

Storage for the full 2020–2026 extract should stay well under 100 MB of parquet plus a DuckDB file of similar size. The snapshot zip of the data retrieved on 7 December 2026, including the July–September Elspot quarter, is about 2 MB.

`research/run_all.py` describes every stored hour from local 1 January 2020 through the latest delivery timestamp, including 2025 and 2026. Price-only hours stay in the price chapter. Zone residual demand uses hours that have both settlement and a complete hourly price. 2026 is labelled `examined` and is not treated as an untouched holdout. Do not download `Forecasts_Hour` for this milestone.
