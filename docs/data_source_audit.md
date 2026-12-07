# DK1 Energinet data-source audit

Phase 1A research note for the DK1 Power Market Engine.

This document records what Energinet actually publishes for the four datasets that will feed the warehouse. It is an input to ingestion design. It does not implement that design.

Evidence is labelled throughout:

- **Metadata.** Text returned by `GET /meta/dataset/{datasetName}` on 7 December 2026.
- **Observed.** A row, count, or timestamp returned by `GET /dataset/{datasetName}` on 7 December 2026.
- **Interpretation.** An economic reading of those facts. It is not an Energinet definition.
- **Unresolved.** A question the audit did not close. It is not a finding.

## A. Scope and methodology

**Audit date.** 7 December 2026. Live calls were made in the early morning, Europe/Copenhagen (CET, UTC+1).

**Official API.** `https://api.energidataservice.dk`

No API key was used. The platform documents itself as free of charge.

**Metadata endpoint.** `GET /meta/dataset/{datasetName}`

**Record endpoint.** `GET /dataset/{datasetName}`

**Datasets read in full at metadata level.**

| Dataset | Dataset id | Metadata `lastMetadataUpdate` string |
| --- | --- | --- |
| ProductionConsumptionSettlement | 57 | 2026-10-29T07:57:19 |
| Elspotprices | 30 | 2026-01-08T11:23:36 |
| DayAheadPrices | 129 | 2026-10-26T10:09:10 |
| Forecasts_Hour | 40 | 2026-05-28T10:39:44 |

Those `lastMetadataUpdate` strings are as returned. **Unresolved.** The metadata payload does not state their timezone.

**Supporting reads, used only where a primary dataset points at them.**

- `GET /meta/dataset` returned a catalog of 100 dataset records. `offset` and `limit` did not paginate that response.
- `GET /news`, news item 154, on the DataHub upgrade.
- Metadata for `Forecasts_5Min`, `CO2EmisProg`, `GenerationProdTypeExchange`, `PowerSystemRightNow`, and `ElectricityProdex5MinRealtime`, because the four primary texts name them or because the catalog was searched for a consumption forecast.
- The public API guide at `https://www.energidataservice.dk/guides/api-guides`.

**Query rules that were checked, not assumed.**

The API guide states that `start` is inclusive, `end` is exclusive, and that both bounds are Danish local time, even when the dataset's time-range column is UTC. **Observed.** This request:

`GET /dataset/ProductionConsumptionSettlement?start=2026-11-27T00:00&end=2026-11-27T01:00&filter={"PriceArea":["DK1"]}`

returned one row, `HourDK = 2026-11-27T00:00:00`, `HourUTC = 2026-11-26T23:00:00`.

JSON datetimes have no `Z` and no numeric offset. The column name carries the zone. `00:00` is the start of the interval `00:00–00:59` in that column's zone. A normal Danish day has 24 hourly intervals. The spring transition has 23. The autumn transition has 25.

The response envelope is `total`, `filters`, `sort`, `limit`, `dataset`, `records`. **Observed.** A six-hour DK1 Elspot request with `limit=2` returned `total: 2`. In that response, `total` followed the page size. The guide's worked examples also show `total` equal to `limit`. **Interpretation.** Do not treat `total` as the size of the match. Page with `offset` until a short page.

The guide states that filter values use equality only, and that `limit=0` returns all rows. Dataset calls are rate-limited. HTTP 429 returns `Retry-After` and a message of the form "Rate limit is exceeded. Try again in N seconds." Limits are described as dataset-specific.

**What was not done.** The full history was not downloaded. Gap counts below are for the windows that were requested. A closed accounting identity on those windows is not a proof for every hour since 2005.

## B. Dataset findings

### B.1 ProductionConsumptionSettlement

**Metadata.** Title: "Production and Consumption - Settlement". Description: "Production and consumption based on settlement data from Datahub. Data from 2005, but please note additional info in comments."

| Property | Value |
| --- | --- |
| Resolution | 1 hour (PT1H) |
| Update frequency | P1D |
| Time-range column for `start`/`end` | `HourUTC` |
| Primary key | `HourUTC`, `PriceArea` |
| `dataFrom` | 2005-01-01T00:00:00 |
| `dataTo` on 7 December 2026 | 2026-11-27T00:00:00 |
| `lastDataUpdate` string | 2026-12-06T07:21:25 |
| Price areas in the validation rule | DK1, DK2 |
| Published | 2020-09-01 |

`dataFrom` and `dataTo` align with Danish local interval starts, not with `HourUTC`. **Observed.** The newest DK1 row in a descending sample was `HourDK = 2026-11-27T00:00:00`, `HourUTC = 2026-11-26T23:00:00`, which matches `dataTo`. On the morning of 7 December that is about ten days behind the clock, inside the published delay.

**Metadata, reporting.** Data are updated with a 9–15 day delay. Measurement data may be updated for up to two years. Energinet states that data are normally 99 percent correct after 15 days and 99.9 percent correct after three months, with the last routine update after three months. The same comment also recommends requesting a larger history once a month because data may be updated up to six months back. A daily call after 08:30 CET is described as enough for the latest publication. There is no revision identifier on the row. **Interpretation.** One download is the latest publication, not the publication that existed on a historical day.

**Timestamp fields.** `HourUTC` (primary key, UTC interval start). `HourDK` (Danish interval start, not part of the key).

**Identifier.** `PriceArea`.

**Volume fields.** All of the following were present in metadata and in the DK1 sample. Units are the metadata units.

Production, MWh, except where noted:

- `CentralPowerMWh`
- `LocalPowerMWh`
- `CommercialPowerMWh`
- `LocalPowerSelfConMWh` — unit string "MWh per hour"
- `OffshoreWindLt100MW_MWh`
- `OffshoreWindGe100MW_MWh`
- `OnshoreWindLt50kW_MWh`
- `OnshoreWindGe50kW_MWh`
- `HydroPowerMWh`
- `SolarPowerLt10kW_MWh`
- `SolarPowerGe10Lt40kW_MWh`
- `SolarPowerGe40kW_MWh`
- `SolarPowerSelfConMWh`
- `UnknownProdMWh`

Exchange, MWh, negative = export, positive = import:

- `ExchangeNO_MWh`
- `ExchangeSE_MWh`
- `ExchangeGE_MWh` (Germany; the field name is `GE`, not `DE`)
- `ExchangeNL_MWh`
- `ExchangeGB_MWh`
- `ExchangeGreatBelt_MWh`

Balance and other MWh fields:

- `GrossConsumptionMWh`
- `GridLossTransmissionMWh`
- `GridLossInterconnectorsMWh`
- `GridLossDistributionMWh`
- `PowerToHeatMWh`

**Limitations.** See sections D and F. The important ones are the 2020 classification break, termination of commercial self-consumption at 2026-09-01 00:00 UTC, settlement delay and revision, and transmission-loss values from 18 November 2026 that are not usable as MWh losses until Energinet revalidates them.

### B.2 Elspotprices

**Metadata.** Title: "Elspot Prices (Discontinued – see description)". Description: "This dataset is no longer updated. For data after 2025-09-30 see Day-Ahead Prices." The series is the day-ahead spot price for Denmark and neighbouring areas. Update frequency is `N/A`. There is no `dataTo` and no `lastDataUpdate`.

| Property | Value |
| --- | --- |
| Resolution | 1 hour (PT1H) |
| Time-range column | `HourUTC` |
| Primary key | `HourUTC`, `PriceArea` |
| `dataFrom` | 1999-07-01T00:00:00 |
| Areas in the validation rule | DK1, DK2, DE, SE3, SE4, NO2, SYSTEM |

**Timestamp fields.** `HourUTC`, `HourDK`. Same interval convention as settlement. `HourDK` is not part of the key.

**Identifier.** `PriceArea`.

**Price fields.**

| Field | Metadata unit | Metadata description |
| --- | --- | --- |
| `SpotPriceEUR` | EUR per MWh | Day-ahead spot price in the price area |
| `SpotPriceDKK` | DKK per MWh | Day-ahead spot price in the price area |

**Metadata.** From 1 February 2025, `SpotPriceDKK` is calculated from `SpotPriceEUR` and the Danmarks Nationalbank euro rate, and may differ from Danish spot prices published elsewhere. From 7 February 2025 the SYSTEM price is no longer available.

**Observed, DK1 coverage.** The earliest DK1 row is `HourUTC = 1999-06-30T22:00:00`, `HourDK = 1999-07-01T00:00:00`, `SpotPriceEUR = 12.89`, `SpotPriceDKK = 95.730003`. That local start matches `dataFrom`. The latest DK1 row is `HourUTC = 2025-09-30T21:00:00`, `HourDK = 2025-09-30T23:00:00`, `SpotPriceEUR = 92.540001`, `SpotPriceDKK = 690.700059`. A local-time window from 30 September 2025 00:00 through 1 October 2025 06:00 returned 24 DK1 hours, all on 30 September, with no null prices and no gap between consecutive `HourUTC` values.

**Observed, SYSTEM.** The latest SYSTEM row is `HourUTC = 2025-02-06T22:00:00`, `HourDK = 2025-02-06T23:00:00`, `SpotPriceEUR = 43.27`. That is the last hour of 6 February local, which matches "unavailable from 7 February 2025".

**Limitations.** The dataset is discontinued. The end date in the description is a calendar date ("after 2025-09-30"), not an hour. The exact last interval was verified for DK1, not for every price area. SYSTEM ends earlier. DKK is not a second clearing price from 1 February 2025 onward. Negative and zero prices occur; see section E of the price discussion below.

### B.3 DayAheadPrices

**Metadata.** Title: "Day-Ahead Prices". Description: day-ahead prices for Denmark and neighbouring countries in the Nord Pool market. The prose names Norway, Sweden, Finland, and Germany. The column validation rule is narrower: DK1, DK2, DE, NO2, SE3, SE4. For data before 2025-10-01 the metadata points back to Elspotprices at hourly resolution.

| Property | Value |
| --- | --- |
| Resolution | 15 minutes (PT15M) |
| Update frequency | P1D |
| Time-range column | `TimeUTC` |
| Primary key | `TimeUTC`, `TimeDK`, `PriceArea` |
| `dataFrom` | 2025-10-01T00:00:00 |
| `dataTo` on 7 December 2026 | 2026-12-07T23:45:00 |
| `lastDataUpdate` string | 2026-12-06T13:07:37 |
| Published | 2025-06-11 |

`TimeUTC` and `TimeDK` are both "from" timestamps. The dataset resolution sets the interval length, so each stamp opens a 15-minute period.

**Price fields.**

| Field | Metadata unit | Metadata description |
| --- | --- | --- |
| `DayAheadPriceEUR` | EUR per MWh | Day-ahead price for the price area in EUR |
| `DayAheadPriceDKK` | DKK per MWh | Day-ahead price in DKK, calculated from the EUR price and the Nationalbank euro rate |

**Observed, DK1.** The first row is `TimeUTC = 2025-09-30T22:00:00`, `TimeDK = 2025-10-01T00:00:00`, `DayAheadPriceEUR = 102.599998`, `DayAheadPriceDKK = 766.001325`. The next stamps are 22:15, 22:30, and 22:45 UTC. A window covering local 30 September through local 2 October returned 96 DK1 rows, all of them local 1 October, every step 900 seconds, no null EUR or DKK, no duplicate `TimeUTC`. The newest row in a descending sample was `TimeUTC = 2026-12-07T22:45:00`, `TimeDK = 2026-12-07T23:45:00`, `DayAheadPriceEUR = 150.279999`, which matches metadata `dataTo` on the audit date. `dataTo` will move as new delivery days are published. It is not a historical end.

**Observed, other areas.** DK1, DK2, DE, and NO2 returned at least one row. `PriceArea = FI` returned zero rows. SE3 and SE4 are in the validation rule. A confirming read was not completed after HTTP 429. **Unresolved** for SE3 and SE4.

**Metadata, publication clock.** The dataset comment says that calling between 13:00 and 14:00 CET is enough to pick up the next delivery day. That is after the day-ahead auction. It says nothing about a forecast of the price being available before gate closure.

**Limitations.** Quarter-hour native resolution. DKK is a conversion of EUR for the whole series. The description mentions Finland; the validation rule and a direct FI query do not. `TimeDK` is part of the primary key, but the repeated local quarter on an autumn DST day is distinguished by `TimeUTC`. Keying on `TimeDK` alone collides.

### B.4 Forecasts_Hour

**Metadata.** Title: "Forecast Wind and Solar Power, Hour Resolution". Description: "Forecast of wind and solar power with a resolution of one hour." Resolution PT1H. Update frequency PT5M. Time-range column `HourUTC`. Primary key `HourUTC`, `PriceArea`, `ForecastType`. `dataFrom` 2019-10-31T00:00:00. No `dataTo`. Areas in the validation rule: DK1, DK2, DE, NO2, SE3, SE4.

The hourly values are calculated from `Forecasts_5Min`. The documented hour-ending example, for the hour from 14:00 to 15:00, is:

`((value at 14:00) / 2 + (all values from 14:05 to 14:55) + (value at 15:00) / 2) / 12`

`Forecasts_5Min` measures those inputs in MW. **Interpretation.** The resulting hourly number is an average megawatt, labelled "MWh per hour", and therefore equals MWh during that hour. It is not a sum of the 5-minute MW readings.

**Fields verified in metadata and in DK1 samples.**

| Field | Type | Unit | Role |
| --- | --- | --- | --- |
| `HourUTC` | datetime | none stated | Delivery-hour start, UTC. Primary key |
| `HourDK` | datetime | none stated | Delivery-hour start, Danish time |
| `PriceArea` | string | none stated | Bidding zone. Primary key |
| `ForecastType` | string | text | `Solar`, `Offshore Wind`, or `Onshore Wind`. Primary key |
| `ForecastDayAhead` | number | MWh per hour | Next-day forecast |
| `ForecastIntraday` | number | MWh per hour | Intraday horizon |
| `Forecast5Hour` | number | MWh per hour | About five hours ahead |
| `Forecast1Hour` | number | MWh per hour | About one hour ahead |
| `ForecastCurrent` | number | MWh per hour | Forecast for the current time |
| `TimestampUTC` | datetime | none stated | When the current forecast was made, UTC |
| `TimestampDK` | datetime | none stated | When the current forecast was made, Danish time |

`ForecastType` values returned for DK1 were exactly `Offshore Wind`, `Onshore Wind`, and `Solar`. One row per delivery hour and type. No second vintage row was returned for the same key.

**Metadata, category meaning.** Offshore wind in this dataset covers parks with capacity above 100 MW. Smaller offshore parks are included in onshore wind. The 5-minute metadata adds that "offshore" in system operation refers to the substation, whereas energy statistics use the location of the turbine, and that comparison with actual generation is only relevant for total wind. Thor is not included. Data are missing for 12–16 April 2024 and "will not be available." The 5-minute caution separately says offshore data for 6–8 May 2026 are missing and will not be available. The hourly caution does not mention May 2026.

**Metadata, clocks.** `ForecastDayAhead` is published at 18:00 Danish time and generated at 17:50. The 5-minute text says the day-ahead values are updated close to 18:00 local time for the following day. `ForecastIntraday` is described as "the forecast for the coming day at 6am Danish time zone." The 1-hour and 5-hour forecasts are released up to 15 minutes before the start of the forecast and may be updated until one minute before, up to three times. Solar forecasts are not updated between 18:00 and 06:00. The hourly comment says there is then no 5-hour solar forecast between 23:00 and 11:00. The 1-hour solar comment says there is no 1-hour solar forecast between 19:00 and 07:00.

**Limitations.** See section E. The structural point is that `TimestampUTC` dates `ForecastCurrent` only. `ForecastDayAhead` has a documented publication clock and no issue timestamp of its own. Historical vintages of each horizon are not stored.

## C. Price history transition

The two price datasets must not be pasted into one column. They differ in field names, resolution, primary key, and the period they cover.

### C.1 Observed DK1 edges

| Edge | UTC interval start | Danish local interval start | EUR/MWh | DKK/MWh |
| --- | --- | --- | --- | --- |
| First Elspot row | 1999-06-30 22:00 | 1999-07-01 00:00 | 12.89 | 95.730003 |
| Last Elspot row | 2025-09-30 21:00 | 2025-09-30 23:00 | 92.540001 | 690.700059 |
| First DayAhead row | 2025-09-30 22:00 | 2025-10-01 00:00 | 102.599998 | 766.001325 |

**Metadata agrees on the calendar frame.** Elspot `dataFrom` is 1999-07-01T00:00:00 and the resolution is one hour. The description sends the reader to DayAheadPrices for data after 2025-09-30. DayAhead `dataFrom` is 2025-10-01T00:00:00 and the resolution is 15 minutes. The description sends the reader to Elspotprices before 2025-10-01.

**Observed.** The Elspot hour that opens at 21:00 UTC on 30 September 2025 is the last DK1 hourly interval. The next delivery interval opens at 22:00 UTC, which is 00:00 Danish summer time on 1 October 2025, and it is a 15-minute DayAhead price. The windows around the join contained no DK1 Elspot row on 1 October and no DK1 DayAhead row on 30 September. **Interpretation.** For DK1, the delivery intervals abut. They do not overlap, and the join itself has no missing hour. This was not checked hour-by-hour for DE, NO2, SE3, or SE4.

The first DayAhead hour's four EUR prices were 102.599998, 92.239998, 86.029999, and 85.389999. Their arithmetic mean is 91.5649985 EUR/MWh. That mean equals none of the four quarters.

Local 12–18 January 2026, a winter week with no DST change, returned 672 DK1 quarters: 96 on each of seven dates, every step 15 minutes, no null EUR. That is evidence for those seven dates only.

### C.2 Native quarter-hour price and a derived hourly average

A native `DayAheadPriceEUR` is the day-ahead clearing price for one 15-minute market time unit. Its unit is EUR per MWh. It applies to the 15 minutes that begin at `TimeUTC`. Market participants cleared that quarter, not an hour.

An hourly series after 30 September 2025 is a derived statistic. For each UTC hour, take the four quarters whose `TimeUTC` falls in `[H, H+1 hour)`. If all four EUR values are present, the hourly price is their arithmetic mean, still in EUR/MWh. If fewer than four are present, the hour is incomplete and must be flagged. Missing quarters are not interpolated. The original quarters stay in their own table.

The mean is not a price that was cleared for the hour. Because quarters inside one hour can differ by tens of euros, replacing the hour with the first quarter, the last quarter, or a copied hourly stamp would change the history. Grouping must use UTC. On the autumn DST day the same local clock time occurs twice; those two quarters belong to two UTC hours. On the spring DST day the local day has 92 quarters, not 96.

### C.3 EUR and DKK

**Metadata.** DayAhead DKK is the EUR price times the Nationalbank euro rate for the whole series. Elspot DKK is documented as that calculation from 1 February 2025. **Observed.** On local 1 October 2025 the DKK/EUR ratio is 7.4659 on every quarter of the day. The last Elspot hour has ratio 7.4638. The first Elspot hour, in 1999, has ratio 7.4267. A zero EUR price on local 30 March 2025 07:00 has DKK 0.0. Negative EUR prices have negative DKK prices.

**Interpretation.** From 1 February 2025 in Elspot, and for all of DayAhead, DKK is a converted copy of EUR. It is not an independent market observation and must not be treated as a second price series. **Unresolved.** The metadata does not state the DKK construction before 1 February 2025. The 1999 ratio is consistent with a conversion, but that is not a documented formula.

### C.4 Negatives, zeros, and one extreme

Prices are kept as published, including negatives and zeros.

**Observed.**

- Lowest DK1 Elspot row returned by sorting `SpotPriceEUR` ascending: `HourUTC = 2023-07-02T12:00:00`, `HourDK = 2023-07-02T14:00:00`, EUR −440.100006, DKK −3277.389893.
- Local 30 March 2025 (Elspot, spring DST day, 23 hours): nine negative hours and one exact zero. The low is −13.39 EUR/MWh.
- Local 25 October 2026 (DayAhead): minimum −0.01 EUR/MWh, with both negative quarters and exact zeros.
- Local 29 March 2026 (DayAhead): minimum −0.01 EUR/MWh.

**Interpretation.** Any transform that cannot represent a negative price, including a logarithm, is incompatible with this history.

## D. Physical accounting

### D.1 What GrossConsumptionMWh is

**Metadata.** `GrossConsumptionMWh` is "the total gross consumption including losses in the electricity grid", calculated as the sum of all production, including self-consumption, plus the sum of exchange. The note says it includes commercial power self-consumption and is therefore higher than gross consumption in `GenerationProdTypeExchange`. It also says commercial self-consumption is uncertain, overlaps solar self-consumption, and is to be excluded from "total consumption".

The same metadata gives two rearrangements:

- Consumption through the grid = `GrossConsumptionMWh − SolarPowerSelfConMWh − LocalPowerSelfConMWh`.
- Net consumption = `GrossConsumptionMWh − GridLossTransmissionMWh − GridLossDistributionMWh`.

`GridLossInterconnectorsMWh` is not included in gross consumption, because gross consumption is measured from the internal Danish connection point. `PowerToHeatMWh` is already inside gross consumption and "should not be added". It covers electric boilers and large heat pumps, grid delivery only.

**Interpretation.** `GrossConsumptionMWh` is a balance identity. It is not an independent meter of electricity demand. Load, in the economic sense used later for residual load, has to be defined on purpose from this identity. It is not read off a column called demand.

### D.2 The sum that closed on the inspected windows

**Observed.** On every window below, DK1 `GrossConsumptionMWh` equalled the sum of the production columns and the six exchange columns, once a null addend was left out of the sum. The largest absolute gap was 0.000229 MWh, on local 31 December 2019. Several windows closed to 0.0 or to a few millionths of a MWh. No duplicate `HourUTC` appeared in these windows.

Inspected windows:

- The five latest DK1 hours, from local 20:00 on 26 November 2026 through the hour starting 27 November 2026 00:00. Largest absolute gap about 5×10⁻¹³ MWh. `LocalPowerSelfConMWh` was null.
- Local 1 January 2005 (24 hours). Maximum absolute gap 0.000176 MWh.
- Local 30 September 2008 and 1 October 2008.
- Local 15 June 2019.
- Local 30 December 2019 through 2 January 2020.
- Local 30 December 2020 through 2 January 2021.
- Local 15 December 2023, 15 June 2024, and 15 June 2026.
- Every local day from 30 August 2026 through 17 September 2026 (456 hours, 24 per day).

The addends are:

`CentralPowerMWh`, `LocalPowerMWh`, `CommercialPowerMWh`, `LocalPowerSelfConMWh`, `OffshoreWindLt100MW_MWh`, `OffshoreWindGe100MW_MWh`, `OnshoreWindLt50kW_MWh`, `OnshoreWindGe50kW_MWh`, `HydroPowerMWh`, `SolarPowerLt10kW_MWh`, `SolarPowerGe10Lt40kW_MWh`, `SolarPowerGe40kW_MWh`, `SolarPowerSelfConMWh`, `UnknownProdMWh`, `ExchangeNO_MWh`, `ExchangeSE_MWh`, `ExchangeGE_MWh`, `ExchangeNL_MWh`, `ExchangeGB_MWh`, `ExchangeGreatBelt_MWh`.

Leaving a null out of the sum is numerically the same as adding zero. It is not evidence that the physical flow was zero. `ExchangeGB_MWh` null means the series is absent. `ExchangeNL_MWh` equal to 0.0 means a stored zero.

**This is not a universal historical identity.** Hours outside these windows were not tested. A later publication can revise a settled hour. The result says that, on the dates that were read, Energinet's published gross consumption is this sum, including exchanges and including self-consumption when that column is filled.

**Tolerances.** The 0.000229 MWh gap is an observed source discrepancy. It is not the forecast-reconciliation tolerance. Forecast coherence keeps the strict mathematical tolerance of 1e-6 on `sum(bottom_level_forecasts) − total_generation_forecast` and on `y_hat − S @ b_hat`. A check of published settlement against its addends uses a separate source-accounting tolerance. That tolerance must reflect the documented numerical precision of these MWh series, including the observed 0.000229 MWh discrepancy, and it remains configurable. It is not fixed at 1e-6.

`PowerToHeatMWh` was not required for the sum to close. That matches the metadata instruction not to add it.

`GridLossTransmissionMWh` and `GridLossDistributionMWh` were not required for the sum to close. They are components Energinet locates inside gross consumption, not extra terms. From 21 November 2026 the transmission-loss column is larger than gross consumption itself, so the metadata net-consumption formula produces a large negative on those hours. See section F. Those five late hours still closed, because the loss columns are not addends. The full days of 18–26 November were not retested: the loss extract did not include the production and exchange columns.

### D.3 Categories

**Offshore wind.** Two settlement fields, split at 100 MW of installed capacity: `OffshoreWindLt100MW_MWh` and `OffshoreWindGe100MW_MWh`. Both are MWh. Both were non-null on the 2019 and later sample days, including hours with small positive output. **Interpretation.** They can be added to each other to form settlement offshore wind. They cannot be treated as the `ForecastType` value `Offshore Wind`. That forecast is parks above 100 MW, uses a substation definition in the 5-minute metadata, puts smaller offshore into onshore, and excludes Thor.

**Onshore wind.** `OnshoreWindLt50kW_MWh` and `OnshoreWindGe50kW_MWh`, split at 50 kW. Same conclusion: additive as settlement onshore wind, not identical to forecast onshore wind.

**Solar.** Three size classes and one self-consumption residual.

- `SolarPowerLt10kW_MWh`: below 10 kW.
- `SolarPowerGe10Lt40kW_MWh`: metadata description, "between 10 and 40 kW (10 kW included)". The field name is `Ge10Lt40`. The next column is defined as greater than or equal to 40 kW.
- `SolarPowerGe40kW_MWh`: at least 40 kW.
- `SolarPowerSelfConMWh`: estimated production consumed rather than released to the grid. Metadata defines it as modelled production minus actual production. The same sentence says that when the modelled value is smaller than the actual value, "the local power self-consumption is set to zero." That phrase sits inside the solar-column description. The validation rule is `>= 0`. The comment says the estimate uses real-time measurements, small errors are not corrected later, and nighttime output can appear.

**Metadata.** "Solar power divided into the four columns from 2020. Before 2020 all solar power is placed in SolarPowerSelfConMWh."

**Observed.** Local 31 December 2019 at 12:00: the three size columns are 0.0 and `SolarPowerSelfConMWh` is 119. Local 1 January 2020 at 12:00: the size columns are 1, 0, and 32, and self-consumption is 35.4. At local midnight the size columns are 0 on both dates, which is night, so the break is visible in daylight and in the other columns that switch on at the same hour. In the four days around New Year 2021, 31 hours have negative `SolarPowerSelfConMWh`. The low is −0.4 at local noon on 31 December 2020, next to 28 MWh in the under-10 kW column. The validation rule is therefore not a hard constraint on the stored numbers.

**Interpretation.** Before local 1 January 2020 the size columns are structural zeros and the self-consumption column is the entire solar series, including midday generation. The column name describes the post-2020 residual. From 2020, the three size columns plus the residual are what enters gross consumption. The residual is a censored model gap. It is not a meter, and adding it to the size columns does not yield a clean "solar generation" concept. On the latest sample hour, local midnight starting 27 November 2026, solar self-consumption is 8.34 MWh and the large-solar column is 8.13 MWh. Metadata allows a small uncorrected nighttime residual. A value of about 8 MWh at midnight in late November is large enough to flag.

**Central power.** `CentralPowerMWh`, MWh, validation `>= 0`. Metadata: electricity from central thermal plants, a named list of stations or any plant above 100 MW. The named list covers both bidding zones; the DK1 row is the DK1 portion. **Observed.** The column is present throughout the samples. On 15 June 2019, 13 of 24 hours are exact zeros, so zero is a real stored state for this column on that day.

**Local power.** `LocalPowerMWh`, MWh. The column description is "sum of production from local combined heat and power units." The comment is wider: all thermal plants whose single purpose is to deliver power to the grid, except central plants, and nearly all of that is CHP except biogas plants. **Metadata, overlap with hydro.** "In some historical data, hydro power included in Local Power." **Observed.** `HydroPowerMWh` already has a daily mean of 4.15 MWh on 1 January 2005, and it is a separate positive column on every later sample day. **Unresolved.** How much hydro, on which dates, remains inside `LocalPowerMWh`. The two columns must not be added and then described as "hydro plus local" for the whole history until that overlap is mapped.

**Commercial power.** `CommercialPowerMWh`, MWh. Metadata: a plant that does not operate only to deliver power to the grid. Waste incineration and other processes are the examples, with electricity as a by-product. The text does not say the column is exclusively the grid-delivered part. The separate self-consumption column is the part not delivered.

**Metadata versus rows.** The dataset comment says "Commercial power separated from local power from 2021." **Observed.** `CommercialPowerMWh` is null for all 24 hours on 15 June 2019 and on 31 December 2019. The first sampled non-null hour is `HourUTC = 2019-12-31T23:00:00`, `HourDK = 2020-01-01T00:00:00`, value 110.585953. On that hour distribution loss is 16.16993 MWh, interconnector loss is 47.69101 MWh, and commercial self-consumption is 16.082251 MWh. On 31 December 2020 the daily means are 109.35 MWh commercial and 357.21 MWh local. On 1 January 2021 they are 112.02 MWh and 435.90 MWh. Local power does not drop by the commercial amount across that New Year. **Interpretation.** In the data as published on 7 December 2026, commercial power appears at local 1 January 2020, together with distribution loss, interconnector loss, and a non-zero commercial self-consumption column. The comment's date of 2021 is not what these adjacent days show. Whether a later revision rewrote 2020 is not testable from one download.

**Hydro.** `HydroPowerMWh`, MWh. "Production from Hydro power," with the local-power overlap noted above. There is no validation rule in the metadata.

**Unknown production.** `UnknownProdMWh`, MWh, validation `>= 0`. "Production without technology information," usually a missing link to Stamdataregistret. **Observed.** Null on 1 January 2005, on 15 June 2019, and through the New Year 2020 window. On 1 January 2021 the daily mean is about 0.001 MWh. On 15 June 2026 the mean is about 5 MWh, with hours up to about 12 MWh. On several days in September 2026 the mean is about 20–40 MWh. **Interpretation.** This is an unexplained technology residual. It has to stay visible. Folding it into another category would invent a classification Energinet did not make.

**Self-consumption.** Two different columns.

`LocalPowerSelfConMWh` has display name "Commercial power self-consumption (terminated)" and unit "MWh per hour". Metadata: production from commercial plants that is not delivered to the grid. The database name predates the split from local power. It became less reliable and is terminated from 1 September 2026. Energinet states that it does not have reliable measurements of self-consumption. Values depend on the metering-point setup, self-consumption is not required in DataHub, and the "real" self-consumption is published yearly in the national declaration.

`SolarPowerSelfConMWh` is the solar residual described above. Metadata says the commercial self-consumption column overlaps it.

**Observed termination.** Last non-null commercial self-consumption: `HourUTC = 2026-08-31T23:00:00`, `HourDK = 2026-09-01T01:00:00`, value 36.858882. First null: `HourUTC = 2026-09-01T00:00:00`, `HourDK = 2026-09-01T02:00:00`. September 2026 is still CEST (UTC+2), so UTC midnight falls at 02:00 Danish time and splits the local calendar day. Before that hour, summer 2026 sample means are on the order of 70–150 MWh. After it, the column is null and gross consumption no longer includes it. The identity still closes. **Interpretation.** Gross consumption changes definition at that UTC hour, by the amount previously in this column. On 15 June 2019 the column is 0.0 for all 24 hours, which is a stored zero, not a null.

Both self-consumption columns enter the gross sum when they are non-null. **Unresolved.** The MWh of overlap between them. Subtracting both from gross, which is what Energinet suggests for "total consumption", may remove a shared quantity twice. The data do not identify the shared part.

**Cross-border and Great Belt exchanges.** Signed MWh. Negative is export from the price area, positive is import. Great Belt is the DK1–DK2 link, not a foreign border, and it is still an exchange in the DK1 identity. **Observed pattern, which is not a commissioning history.**

| Column | Pattern in the samples |
| --- | --- |
| `ExchangeGB_MWh` | Null on 15 June 2019, 31 December 2019, and 1–2 January 2021. Non-null on 15 December 2023, with 15 exact zeros and a range of about −111 to +134 MWh. On 15 June 2024 every hour is negative, daily mean about −935 MWh |
| `ExchangeNL_MWh` | 0.0 for all 24 hours on 15 June 2019. Large flows on 30–31 December 2019 (daily means about −700 MWh). 0.0 again on 30–31 December 2020 and 1 January 2021. Non-zero on 15 December 2023 and 15 June 2024 |
| `ExchangeNO_MWh`, `ExchangeSE_MWh`, `ExchangeGE_MWh`, `ExchangeGreatBelt_MWh` | Non-null on the 2019 and later days, with both signs |

**Unresolved.** The first non-null hour of `ExchangeGB_MWh` lies somewhere between 2 January 2021 and 15 December 2023. Stored zeros on `ExchangeNL_MWh` are not distinguished by the API from hours of true zero flow.

**Grid losses.**

- `GridLossTransmissionMWh`, MWh. Internal transmission loss, including the Great Belt connection, excluding other interconnectors. Metadata: the series starts 1 October 2008, and before that a zero is actually a null. **Observed.** All 24 hours on 1 January 2005 are 0.0. The daily mean on 30 September 2008 is already about 68.8 MWh, so non-zero values begin on or before that date, not strictly on 1 October. Means stay in a roughly 50–130 MWh band on the 2008, 2019, 2020, 2023, 2024, summer 2026, September 2026, and early November 2026 samples. They do not stay there after 18 November 2026. See section F.
- `GridLossDistributionMWh`, MWh, validation rule `> 0`. Metadata dates the column from 1 January 2021. **Observed.** Null for all of 15 June 2019 and 30–31 December 2019. Non-null from local 1 January 2020, including 16.17 MWh at local midnight. The rule `> 0` does not describe the years when the column is null.
- `GridLossInterconnectorsMWh`, MWh. Not inside gross consumption. Same 2020-01-01 appearance, against a metadata date of 2021-01-01. On the late November 2026 hours where transmission loss is tens of thousands of MWh, interconnector loss stays on the order of 4–30 MWh.

**Grid-delivered generation, as an interpretation.** A derived series equal to the production columns except the two self-consumption columns matches the metadata for those two columns: they are the energy not delivered to the grid. It is a fair reading for 2020 onward, with `UnknownProdMWh` kept separate so that missing technology is not relabelled. It is not a fair reading before 2020, because solar then sits entirely in `SolarPowerSelfConMWh`. Commercial power's own description does not say "grid-delivered only"; the split between `CommercialPowerMWh` and `LocalPowerSelfConMWh` is the evidence for that reading, and it starts in the published data at local 1 January 2020.

### D.4 What cannot be claimed

A single domestic generation partition that means the same thing from 2005 through 2026 cannot be formed by adding these columns unchanged. The obstacles are:

- Solar changes meaning at local 1 January 2020.
- Commercial power, distribution loss, and interconnector loss change publication status at that same hour, not at the 2021 date in the comment.
- Commercial self-consumption changes publication status at 2026-09-01 00:00 UTC, and overlaps solar self-consumption by an unknown amount.
- Hydro may overlap local power on part of the history.
- Unknown production is unclassified energy, and it grows over time.
- Exchanges are required for gross consumption to close, and they are not domestic generation.
- Losses are not an independent check on the sum, and from 18 November 2026 the loss columns are a data-quality problem.
- `GenerationProdTypeExchange` is a different classification. On the settlement sample hour `TimeUTC = 2026-11-26T23:00:00` its `Version` is `Initial`. Its own fuel-plus-exchange identity closes at `GrossCon` 3401.78 MWh. Settlement gross on that hour is 3404.38 MWh. Settlement central + local + commercial is 544.40 MWh. The generation fuel sum (biomass, biogas, waste, fossil gas, fossil oil, fossil hard coal) is 660.64 MWh. Settlement offshore is 204.30 MWh. Generation offshore is 125.69 MWh. Generation onshore is 220.01 MWh. Settlement onshore is 262.83 MWh. Generation hydro is 0. Settlement hydro is 1.45 MWh. Generation `ExchangeGermany` is −722.56 MWh. Settlement `ExchangeGE_MWh` is −722.5545 MWh. **Metadata.** That dataset keeps only the "best" version per hour (Initial from SCADA, Preliminary after about 8–10 days, Final on 1 June the following year). Version is not part of the key, so earlier versions are overwritten. It cannot repair the settlement taxonomy, and it is not a point-in-time history.

## E. Forecast availability

The proposed operational origin for a day-ahead DK1 price forecast is 11:00 Europe/Copenhagen on D-1, before the 12:00 gate. A predictor is usable at that origin only if it was already published by then.

### E.1 Delivery time and issue time

`HourUTC` and `HourDK` are delivery times. They say which hour the forecast is about. They do not say when the forecast was made.

`TimestampUTC` and `TimestampDK` are issue times for `ForecastCurrent` only. Metadata: "UTC timestamp at which the current forecast was done."

`ForecastDayAhead`, `ForecastIntraday`, `Forecast5Hour`, and `Forecast1Hour` have no issue-time column. Their clocks come from the metadata text, checked against whether a future delivery day was present.

### E.2 What was stored on the morning of 7 December 2026

**Observed.** A DK1 request with local bounds `start=2026-12-06T00:00` and `end=2026-12-09T00:00` returned local 6 and 7 December only: 144 rows, 48 hours times 3 types. Delivery day 8 December was absent. The latest `TimestampUTC` in that extract is `2026-12-07T00:55:22`, which is 01:55 CET. Earlier hours carry earlier current-forecast stamps. This is the issue time of `ForecastCurrent`, not a single publication clock for the whole extract.

On delivery day 7 December, offshore wind:

- `ForecastDayAhead` and `ForecastIntraday` were filled for all 24 hours. The same was true of onshore wind and solar.
- `Forecast5Hour` was null on 16 of 24 hours, from local 08:00 onward.
- `Forecast1Hour` was null on 20 of 24 hours, from local 04:00 onward.
- `ForecastCurrent` equalled `ForecastIntraday` on all 24 offshore hours. The stamp is `2026-12-06T23:05:22` at local 00:00, `2026-12-07T00:05:22` at local 01:00, and `2026-12-07T00:55:22` from local 02:00 through 23:00.
- On the completed hours of 6 December, `ForecastCurrent` and `ForecastIntraday` differ. Across the 144 rows, they are equal on 97 and different on 47.

**Metadata** places `ForecastDayAhead` at 18:00 Danish time on the day before delivery, generated at 17:50. That is the documented publication schedule. It is not a verified availability timestamp for each stored observation. The column has no issue time. The absence of 8 December in an extract whose latest current-forecast stamp is 01:55 CET on 7 December is consistent with that schedule. It is not consistent with a forecast that already exists at 11:00 on D-1. The audit did not sit on the API at 18:00 and watch the release. The schedule stays in its own field. It is not written into a verified-availability field. `ForecastDayAhead` remains prohibited in the 11:00 D-1 model.

**Metadata** describes `ForecastIntraday` as the forecast for the coming day at 06:00. **Observed.** It was already filled for every hour of 7 December in the extract above, including hours whose current-forecast stamp is 01:55 CET. **Unresolved.** The row does not record when that number was first written. Nothing in the table places it before 11:00 on the previous day.

The 5-hour and 1-hour columns are near-delivery updates. Metadata allows up to three updates in the last 15 minutes. Only one value is stored.

### E.3 Retained history is still a post-gate number

**Observed.** Local 15 June 2024 has 72 DK1 rows, all three types, all five forecast columns non-null, no duplicate keys. `ForecastDayAhead` equals `ForecastCurrent` on 0 of those 72 rows. At local noon, offshore wind is 789.92 (day-ahead), 871.46 (intraday), 938.0 (5-hour), 799.04 (1-hour), and 763.63 (current). `TimestampDK` on that offshore row is 2024-06-15T12:00:50, inside the delivery hour.

Local 6 December 2026 shows the same pattern: completed hours keep a day-ahead number that differs from the later horizons, and `TimestampUTC` sits near delivery.

**Interpretation.** The day-ahead column is not overwritten by the current forecast. It is still one number per hour. The documented schedule, 18:00 on D-1, is after an 11:00 origin and after the 12:00 gate. The stored row does not verify that each historical value was released at that clock. Using the column at 11:00 would still require an availability time the table does not contain, and the schedule itself is after the origin. There is no D-2 column from which an earlier vintage could be rebuilt.

**Observed start.** Metadata `dataFrom` is 2019-10-31T00:00:00. The first DK1 row on that local day is `HourDK` 11:00. Those 13 hours have null day-ahead and null intraday. Local 1 November 2019 has 24 hours and a non-null day-ahead; intraday is null on 8 hours. Usable DK1 day-ahead history in this table starts on 1 November 2019, and it still fails the 11:00 test.

### E.4 Forecast types are not the settlement categories

| ForecastType observed | What the metadata says it is | Settlement fields it must not be equated with |
| --- | --- | --- |
| `Offshore Wind` | Parks above 100 MW. In the 5-minute text, the substation rather than the turbine. Thor excluded | `OffshoreWindLt100MW_MWh` and `OffshoreWindGe100MW_MWh` |
| `Onshore Wind` | Onshore, plus offshore below 100 MW | `OnshoreWindLt50kW_MWh` and `OnshoreWindGe50kW_MWh` |
| `Solar` | Solar. Not updated overnight | The three size columns and `SolarPowerSelfConMWh` |

**Observed solar detail.** On 6 and 7 December 2026, day-ahead solar is the number 0 on 16 of 24 hours. At local 03:00 on 7 December, day-ahead solar is 0 and the intraday and current values are 4.657. The validation rule on every forecast value column is `> 0`. Stored zeros violate that rule. They are real API numbers.

### E.5 No consumption forecast, and no vintage archive

**Observed.** The catalog response of 100 datasets contains no electricity consumption or load forecast. The neighbours that were opened are different objects:

- `CO2EmisProg` is an emissions rate in g/kWh. Metadata: normally released at 15:00 for the following day, then adjusted in intraday. That is after the day-ahead auction, and it is not a MWh volume.
- `PowerSystemRightNow` and `ElectricityProdex5MinRealtime` are realised SCADA series. Metadata says errors will occur and will generally not be corrected. They are not forecasts, and they are not revised into a settlement vintage.
- `Forecasts_Hour` has wind and solar only.

**Unresolved.** If the platform has datasets beyond the 100 returned by `GET /meta/dataset`, this search would not see them. Within the list that was returned, no consumption forecast was identified.

No historical forecast vintage was established. The primary key has no issue time. A re-download of a past delivery hour returns the latest stored horizons, not the forecast as it stood at 11:00 on D-1.

### E.6 Documented holes, checked on the hourly table

**Metadata.** "Due to a technical issue data is missing in the period April 12th–16th 2024 and will not be available."

**Observed, DK1 hourly rows.**

| Local date | Rows | Day-ahead column |
| --- | --- | --- |
| 11 April 2024 | 24 hours, all three types | Filled |
| 12 April 2024 | 24 hours, all three types | Filled |
| 13 April 2024 | No rows | Absent |
| 14 April 2024 | No rows | Absent |
| 15 April 2024 | Solar 24 hours; each wind type 15 hours | Null on every row that exists |
| 16 April 2024 | 24 hours, all three types | Filled |

The caution describes a wider hole than the hourly DK1 extract shows. 13–14 April are empty. 15 April is partial and has no day-ahead value. 12 and 16 April are present.

**Observed, May 2026 offshore, which the hourly caution does not mention.** 6 May: offshore present, day-ahead filled. 7 May: no offshore rows; onshore and solar present. 8 May: 11 offshore hours, day-ahead null on those hours. This lines up only partly with the 5-minute caution that offshore is missing for 6–8 May 2026 and will not be restored.

## F. Data quality and historical breaks

### F.1 UTC and Danish local time

Internal delivery time is `HourUTC` or `TimeUTC`. Danish local time is an attribute, and for DayAhead it is also part of the primary key. `start` and `end` on the API are Danish local times. Converting them as if they were UTC shifts the extract by one hour in winter and two hours in summer. An arbitrary UTC bound can also become an ambiguous local timestamp. On 25 October 2026 local 02:00 occurs twice. On 29 March 2026 local 02:00 does not exist. Requests therefore use a complete local calendar day, and the returned rows are filtered on the exact UTC key.

JSON timestamps are naive strings. The zone is the column.

### F.2 DST and repeated local hours

**Metadata.** 24 local intervals on a normal day, 23 at the spring transition, 25 at the autumn transition.

**Observed.**

| Series | Local day | Row count | Local clock |
| --- | --- | --- | --- |
| Settlement | 25 October 2026 | 25 hours | `HourDK` 02:00 twice. UTC 00:00 and 01:00. Gross consumption 4095.33 MWh and 4027.28 MWh |
| Settlement | 29 March 2026 | 23 hours | No local 02:00. UTC 00:00 is local 01:00. UTC 01:00 is local 03:00 |
| Elspot | 27 October 2024 | 25 hours | Both 02:00 hours kept. EUR 82.230003 and 80.43 |
| Elspot | 30 March 2025 | 23 hours | Local 02:00 absent |
| DayAhead | 25 October 2026 | 100 quarters | 02:00, 02:15, 02:30, and 02:45 each appear twice. The two 02:00 prices are 0.14 and 0.01 EUR/MWh |
| DayAhead | 29 March 2026 | 92 quarters | Local 01:45 is followed by local 03:00 |

UTC remains unique. Deduplicating on the Danish label deletes a real October hour and cannot represent March. A local day does not have 24 hours by construction, and a quarter-hour local day does not have 96 quarters by construction.

### F.3 Settlement delay and revision

**Metadata.** 9–15 day delay. Updates possible for up to two years. Stated accuracy about 99 percent after 15 days and 99.9 percent after three months. A monthly refresh of about six months is recommended. There is also a sentence that the last update is normally after three months. Those two horizons are both in the comment. **Observed.** On the morning of 7 December 2026 the newest DK1 settlement hour starts at local 27 November 2026 00:00. **Unresolved.** How large a revision of a given hour actually is. That requires two downloads of the same key. The audit has one.

### F.4 DataHub 3.0

**Metadata, dataset caution.** The settlement dataset changes as part of the transition to DataHub 3.0. The URL stays. Values are calculated by a different method for dates from 2026-09-01 forward. Commercial power self-consumption is unavailable for an extended period. The caution says this was implemented on 7 October.

**Metadata, news item 154** (`GET https://api.energidataservice.dk/news`). Header: "DataHub technical upgrade: Impact on Energi Data Service datasets in 2026". The returned `lastUpdated` string is 2026-11-24T15:14:46. From 17 September 2026, affected datasets may be unavailable, incomplete, delayed, or replaced, and are then backfilled to 17 September 2026. For settlement, the news table says the URL stays, the values use a different method, commercial self-consumption is unavailable for an extended period, and the expected implementation date is 6 October, marked done. The column comment says termination from 1 September 2026.

The 1 September, 17 September, 6 October, and 7 October dates are all in official text. They are not the same date.

**Observed.** Commercial self-consumption becomes null at 2026-09-01T00:00:00 UTC, as in section D. Transmission-loss magnitudes in September, October, and the first half of November 2026 remain in the same broad band as 2024 and the summer of 2026. **Interpretation.** The documented method change is visible in the self-consumption column at UTC midnight on 1 September. It is not, by itself, the later loss spike. What else in the MWh columns changed under the "different method" was not identified.

`GenerationProdTypeExchange` carries the same DataHub caution: a different method from 2026-09-01. Its version field still held `Initial` on the 27 November hour that was read.

### F.5 Classification changes

These are the breaks the samples support. They are publication changes in the current extract. They are not a reconstructed history of how the columns looked on the day they were first published.

| Break | What the current extract shows |
| --- | --- |
| Before local 1 January 2020 | Solar size columns are 0. Commercial power is null. Distribution loss and interconnector loss are null. Commercial self-consumption is 0.0 on the 2019 days that were read. All sampled solar energy is in `SolarPowerSelfConMWh` |
| From local 1 January 2020 | Size-class solar, commercial power, distribution loss, interconnector loss, and non-zero commercial self-consumption are published. Metadata dates the commercial split and the two loss columns from 2021. The adjacent days do not |
| 2026-09-01 00:00 UTC | `LocalPowerSelfConMWh` becomes null and stays null through the latest hour. Gross consumption no longer includes it |
| Great Britain exchange | Null at least through 2 January 2021. Non-null by 15 December 2023. The first non-null hour was not located |
| Netherlands exchange | Stored zeros and large flows both occur. The column is not a reliable "cable exists" flag without a separate availability series |
| Unknown production | Null early, numerical dust by January 2021, several MWh to a few tens of MWh on 2026 sample days |
| Transmission loss before autumn 2008 | 0.0 on 1 January 2005, which metadata says to read as null. Already about 69 MWh on 30 September 2008 |

Hydro's overlap with local power is metadata. The samples do not measure it.

### F.6 Loss observations from 18 November 2026

**Observed, DK1 daily means of the published MWh columns.** These numbers are the API values. They are not corrected.

| Local day | Transmission mean | Transmission range | Distribution mean | Hours with transmission above gross |
| --- | --- | --- | --- | --- |
| 16 November 2026 | 74.7 | 56.3–99.6 | 124.3 | 0 |
| 17 November 2026 | 80.4 | 20.6–132.1 | 123.1 | 0 |
| 18 November 2026 | 51.1 | 3.0–454.4 | 325.3 | 0 |
| 19 November 2026 | 838.9 | 493.5–1260.6 | 1222.6 | 0 |
| 20 November 2026 | 687.1 | 296.5–991.3 | 1241.1 | 0 |
| 21 November 2026 | 49000.9 | 40330.7–59318.3 | 65.3 | 24 |
| 26 November 2026 | 64358.6 | 55363.0–70799.0 | 90.5 | 24 |

From 21 through 26 November, every hour has `GridLossTransmissionMWh` greater than `GrossConsumptionMWh`. Daily mean gross consumption on 16–26 November is about 2 960–3 890 MWh. A transmission loss of 50 000–70 000 MWh in one hour is not a credible DK1 grid loss. On 19–20 November both loss columns are inflated. On 18 November the transmission maximum jumps while the daily mean is still ordinary, and distribution loss rises. From 21 November distribution loss returns to a familiar magnitude and transmission loss does not.

Dividing the 21 November transmission column by 1 000 would put that day's mean near 49 MWh. That is the same order as earlier days, but 19–20 November would still be wrong, and 18 November is not a uniform factor. **Interpretation.** The series is damaged from 18 November 2026. The damage is not a silent unit fix. The loss columns are not addends of `GrossConsumptionMWh`. The five latest DK1 hours, on the evening of 26 November and at local midnight starting 27 November, still closed. The 18–26 November extract used for the table above did not include the production and exchange columns, so the identity was not retested on every hour of those days.

**Requirement.** Keep the published values. Flag them. Do not clip, delete, or rescale them in the raw store. Revalidate against a later Energinet publication before any loss figure from 18 November 2026 is used in an economic calculation. The metadata net-consumption formula is not usable on the hours where transmission loss exceeds gross consumption.

### F.7 Other quality notes

- The forecast value columns are documented as `> 0` and contain zeros.
- `SolarPowerSelfConMWh` is documented as `>= 0` and contains small negatives around New Year 2021.
- `GridLossDistributionMWh` is documented as `> 0` and is null for long stretches.
- Metadata says some zeros should actually be null. The 2005 transmission-loss zeros are the explicit case. Other zeros were not reclassified by the audit.
- Price samples that were fully counted (the join days, two Elspot DST days, two DayAhead DST days, and 12–18 January 2026) had no null prices and no duplicate UTC keys. That is not a full-history audit.
- `ElectricityProdex5MinRealtime`, opened while searching for forecasts, labels `ExchangeGreatBritain` as "MWh per hour" and the other exchange columns as MW. That inconsistency is metadata on a SCADA dataset. It is not part of the four-dataset warehouse, and it is recorded so that a later join does not inherit it silently.

## G. Unresolved research questions

These are open. They are not findings.

1. How many MWh of `LocalPowerSelfConMWh` are also inside `SolarPowerSelfConMWh`, and on which dates.
2. On which dates, and by how many MWh, hydro production is still inside `LocalPowerMWh`.
3. The first hour `ExchangeGB_MWh` is non-null. The bracket is 2 January 2021 (null) to 15 December 2023 (non-null).
4. Whether `SpotPriceDKK` before 1 February 2025 is the Nationalbank conversion, a Nord Pool DKK publication, or something else. The metadata states the Nationalbank method only from that date.
5. Whether every price area, not only DK1, has the same last Elspot hour and the same first DayAhead quarter.
6. Whether SE3 and SE4 are actually present in DayAheadPrices. They are in the validation rule. The live read was not completed.
7. Whether `GET /meta/dataset` is the complete catalog. It returned 100 records and did not paginate.
8. Whether `ForecastDayAhead` is ever rewritten after 18:00. The column has no issue timestamp.
9. When `ForecastIntraday` is first written. It was filled at 01:55 CET on the delivery day, earlier than a literal reading of "at 6am", and the row does not say how much earlier.
10. The timezone of `lastDataUpdate`, `lastMetadataUpdate`, and news timestamps.
11. What, besides the end of commercial self-consumption, the DataHub "different method" changed in the settlement MWh columns. The official texts name 1 September, 17 September, 6 October, and 7 October 2026 for different parts of the story.
12. Why `GridLossTransmissionMWh` and `GridLossDistributionMWh` become implausible from 18 November 2026, and whether a later publication will replace them. Until that is revalidated, the values stay stored and flagged.
13. The size of settlement revisions. One download cannot show it.
14. Thor's MWh inside settlement `OffshoreWindGe100MW_MWh`, given that the forecast excludes Thor. The exclusion is metadata. The MWh were not separated.
15. A full-history count of missing hours, duplicate keys, and null prices. The sampled windows were complete. The unsampled hours were not.
16. The first non-zero hour of transmission loss near October 2008. It is 0.0 on 1 January 2005 and already about 69 MWh on 30 September 2008.
17. Whether nighttime solar in the settlement extract is the same uncorrected estimation error described in the column comment, or a different metering issue. The midnight value on 27 November 2026 is about 8 MWh in each of two solar columns.

## Reproducibility

Metadata, retrieved 7 December 2026:

- `GET https://api.energidataservice.dk/meta/dataset/ProductionConsumptionSettlement`
- `GET https://api.energidataservice.dk/meta/dataset/Elspotprices`
- `GET https://api.energidataservice.dk/meta/dataset/DayAheadPrices`
- `GET https://api.energidataservice.dk/meta/dataset/Forecasts_Hour`
- `GET https://api.energidataservice.dk/meta/dataset`
- `GET https://api.energidataservice.dk/news`

DK1 record calls used `filter={"PriceArea":["DK1"]}`, `sort` on the UTC column, and `start`/`end` in Danish local time where a window was required. The five-row samples used `limit=5` and a descending UTC sort. The accounting, DST, price-join, forecast, and loss windows used bounded `start` and `end` with a `limit` large enough for that window. They were not a full-history extract.

API guide used for parameter semantics: `https://www.energidataservice.dk/guides/api-guides`.
