# DK1 data dictionary

Field-level dictionary for the four Energinet datasets inspected on 7 December 2026.

Units, types, and descriptions come from `GET https://api.energidataservice.dk/meta/dataset/{datasetName}` unless a cell says **Observed** or **Pending verification**. A column name was not used to invent a unit or a type.

The four datasets are kept separate. `Elspotprices` and `DayAheadPrices` are not merged into one price schema. `Forecasts_Hour` categories are not merged with settlement categories.

JSON datetimes have no numeric offset in the audited payloads. The column name carries the zone. A trailing `Z` on a UTC column is the same instant as the same text without it. `00:00` is the start of the interval that runs to `00:59` in that zone.

Metadata validation accepts the unit string Energinet returned and the same unit written with a slash. `EUR per MWh` and `EUR/MWh` are one price unit. `DKK per MWh` and `DKK/MWh` are one price unit. `EUR/kWh` is a different unit. The loader does not scale it, and it does not promote the batch. Resolution text `1 hour (PT1H)` is the same duration as `PT1H`. `15 minutes (PT15M)` is the same duration as `PT15M`. A different duration is rejected.

No source column on these four datasets is a quality flag. Quality flags used by the warehouse are derived and are not listed as source fields.

## 1. ProductionConsumptionSettlement

Settlement of production, exchanges, and gross consumption. Hourly. Primary key: `HourUTC`, `PriceArea`. Areas in the validation rule: DK1, DK2.

**Historical availability.** Metadata `dataFrom` is `2005-01-01T00:00:00`. Metadata `dataTo` on 7 December 2026 was `2026-11-27T00:00:00`, matching the latest observed DK1 `HourDK`. Publication delay in the dataset comment is 9–15 days. Revisions are described as possible for up to two years, with a recommended monthly re-pull of about six months. There is no vintage identifier.

**Structural breaks that cut across many columns.**

- Local 1 January 2020: solar size classes, commercial power, distribution loss, interconnector loss, and non-zero commercial self-consumption appear in the current extract. Metadata dates the commercial split and the two loss columns from 2021. The adjacent days do not. See the audit.
- `2026-09-01T00:00:00` UTC: `LocalPowerSelfConMWh` becomes null. Gross consumption no longer includes it. DataHub 3.0 texts also name 17 September, 6 October, and 7 October 2026 for related events.
- From local 18 November 2026: `GridLossTransmissionMWh` and `GridLossDistributionMWh` contain values that are not credible as grid losses. They are retained and flagged. They are not corrected in the source record.

### 1.1 Timestamps

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `HourUTC` | Start of the settlement hour in UTC. Metadata: full hours. | None stated | datetime | Delivery interval start, UTC. Primary key, position 1. Canonical key | JSON string has no zone suffix. API `start` and `end` are Danish local time even though this column is the time-range column. Request a complete local calendar day, then filter on this UTC key. An arbitrary UTC bound can fall in the repeated autumn hour or the missing spring hour |
| `HourDK` | Start of the same hour in Danish local time | None stated | datetime | Delivery interval start, Europe/Copenhagen. Not a key | Repeats at the autumn transition (25 hours) and skips an hour at the spring transition (23 hours). Must not be used as a unique key |

### 1.2 Identifiers

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `PriceArea` | Price area | None stated | string | Not a timestamp | Primary key, position 2. Validation rule: DK1, DK2 |

### 1.3 Physical quantities — production

All production columns below are number fields. A null was observed where noted. A stored 0.0 is a different API value from null. Metadata says that some zeros should be read as null; the comment states this explicitly for transmission loss before the loss series exists. Other zeros were not reclassified.

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `CentralPowerMWh` | Electricity from central thermal plants: a named list of stations, or any plant with capacity above 100 MW | MWh | number | Not a timestamp | Validation rule `>= 0`. Exact zeros occur. The named plant list covers both zones; the DK1 row is the DK1 portion |
| `LocalPowerMWh` | Local combined-heat-and-power whose purpose is to deliver power to the grid, excluding central plants. Nearly all CHP, except biogas | MWh | number | Not a timestamp | Metadata: in some historical data, hydro is included in local power. The overlap in MWh is **Pending verification** |
| `CommercialPowerMWh` | Electricity from plants whose main purpose is not only delivery to the grid. Waste incineration and other processes are the examples; electricity is a by-product | MWh | number | Not a timestamp | Null on sampled days in 2019. First sampled non-null value is local 1 January 2020 00:00, 110.585953 MWh. Metadata dates the split from local power at 2021. The published adjacent days show 2020 |
| `LocalPowerSelfConMWh` | Display name: "Commercial power self-consumption (terminated)". Production from commercial plants that is not delivered to the grid. Legacy database name | MWh per hour | number | Not a timestamp | The unit string differs from every other volume column, which is MWh. Energinet states the values are unreliable and that self-consumption is not required in DataHub. Overlaps `SolarPowerSelfConMWh`; the shared MWh are **Pending verification**. Terminated in the column comment from 1 September 2026. Observed null from `HourUTC` `2026-09-01T00:00:00`. Stored 0.0, not null, on the 2019 days that were read. Enters `GrossConsumptionMWh` when non-null |
| `OffshoreWindLt100MW_MWh` | Offshore wind from plants with capacity below 100 MW | MWh | number | Not a timestamp | Not the same category as `Forecasts_Hour` type `Offshore Wind`, which is parks above 100 MW and excludes Thor |
| `OffshoreWindGe100MW_MWh` | Offshore wind from plants with capacity of 100 MW and above | MWh | number | Not a timestamp | Thor's share of this column is **Pending verification**. The forecast dataset excludes Thor |
| `OnshoreWindLt50kW_MWh` | Onshore wind from plants with capacity below 50 kW | MWh | number | Not a timestamp | Not the same category as forecast type `Onshore Wind`, which includes offshore parks below 100 MW |
| `OnshoreWindGe50kW_MWh` | Onshore wind from plants with capacity of 50 kW and above | MWh | number | Not a timestamp | Same forecast mismatch as the row above |
| `HydroPowerMWh` | Production from hydro power | MWh | number | Not a timestamp | No validation rule in metadata. Present as its own column on 1 January 2005 (daily mean about 4.15 MWh) and on later sample days. Historical overlap with `LocalPowerMWh` is **Pending verification** |
| `SolarPowerLt10kW_MWh` | Solar production from plants with capacity below 10 kW | MWh | number | Not a timestamp | Metadata: from 2020 the solar series is split into the four solar columns. Before 2020 all solar is in `SolarPowerSelfConMWh`. Observed 0.0 on 31 December 2019, including at local noon |
| `SolarPowerGe10Lt40kW_MWh` | Solar production. Metadata description: "between 10 and 40 kW (10 kW included)" | MWh | number | Not a timestamp | Same 2020 split. The field name is `Ge10Lt40`. The next column is defined as greater than or equal to 40 kW. The prose description does not itself say that 40 kW is excluded |
| `SolarPowerGe40kW_MWh` | Solar production from plants with capacity of 40 kW and above | MWh | number | Not a timestamp | Same 2020 split. On the latest sample hour, local midnight starting 27 November 2026, the value is 8.13 MWh |
| `SolarPowerSelfConMWh` | Estimated solar production consumed rather than released to the grid. Metadata: modelled production minus actual production. When the modelled value is smaller than the actual value, the metadata says "the local power self-consumption is set to zero." That phrase is inside the solar-column description. Small estimation errors are not corrected later | MWh | number | Not a timestamp | Validation rule `>= 0`. Observed negative values around New Year 2021 (minimum −0.4 MWh at local noon on 31 December 2020). Before 2020 this column holds all solar, including midday generation, so the name describes the post-2020 residual only. Nighttime values occur; about 8.34 MWh at local midnight on 27 November 2026. Whether that night value is the documented estimation error is **Pending verification** |
| `UnknownProdMWh` | Production without technology information, usually a missing link to Stamdataregistret | MWh | number | Not a timestamp | Validation rule `>= 0`. Null on early sample days, about 0.001 MWh mean on 1 January 2021, several MWh to a few tens of MWh on 2026 sample days. Not a technology. Must stay separate |
| `PowerToHeatMWh` | Electricity used by electric boilers and large heat pumps. Grid-delivered only, not self-consumption | MWh | number | Not a timestamp | Already inside `GrossConsumptionMWh`. Metadata: do not add it to the sum. Master data compiled in spring 2026 and written backward; the effect of that backfill on earlier years is **Pending verification** |

### 1.4 Physical quantities — exchanges

Signed energy. Metadata: negative is export from the price area, positive is import. All are MWh, type number. `ExchangeGreatBelt_MWh` is the DK1–DK2 link, not a foreign border, and it is still an addend of DK1 gross consumption.

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `ExchangeNO_MWh` | Exchange with Norway | MWh | number | Not a timestamp | Non-null, both signs, on the 2019 and later sample days |
| `ExchangeSE_MWh` | Exchange with Sweden | MWh | number | Not a timestamp | Same |
| `ExchangeGE_MWh` | Exchange with Germany. The source field name is `GE`, not `DE` | MWh | number | Not a timestamp | Same |
| `ExchangeNL_MWh` | Exchange with the Netherlands | MWh | number | Not a timestamp | Stored 0.0 for entire sample days (15 June 2019, 30–31 December 2020, 1 January 2021) and large flows on other days (30–31 December 2019). A stored zero is not labelled as "cable not in service" |
| `ExchangeGB_MWh` | Exchange with Great Britain | MWh | number | Not a timestamp | Null through at least 2 January 2021. Non-null on 15 December 2023. The first non-null hour is **Pending verification** |
| `ExchangeGreatBelt_MWh` | Exchange across the Great Belt (DK1–DK2) | MWh | number | Not a timestamp | Included in the DK1 gross-consumption sum. Transmission-loss metadata says internal transmission loss includes the Great Belt connection |

### 1.5 Physical quantities — balance and losses

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `GrossConsumptionMWh` | Sum of all production, including self-consumption, plus the sum of exchange. Metadata calls this total gross consumption including losses in the electricity grid | MWh | number | Not a timestamp | A balance identity, not an independent demand meter. On every window inspected on 7 December 2026 it matched the production and exchange columns when null addends were omitted. Largest absolute gap 0.000229 MWh, on 31 December 2019. That source discrepancy is not the 1e-6 forecast-reconciliation tolerance. The source-accounting tolerance is configurable and follows the documented numerical precision of the MWh series. The gap is not a proof for untested hours. Signed exchange belongs in this consumption balance. The series is still an accounting identity, with self-consumption overlap and historical breaks. Definition changes when `LocalPowerSelfConMWh` becomes null on 2026-09-01 00:00 UTC, and when solar and commercial columns change publication status at local 1 January 2020. Metadata: higher than gross consumption in `GenerationProdTypeExchange` because commercial self-consumption is included; that self-consumption overlaps solar self-consumption and should be excluded from "total consumption". Grid consumption = gross minus the two self-consumption columns. Net consumption = gross minus transmission loss minus distribution loss. Interconnector loss is outside gross |
| `GridLossTransmissionMWh` | Internal transmission loss, including the Great Belt connection, excluding other interconnectors | MWh | number | Not a timestamp | Metadata: series from 1 October 2008; before that, zero is actually null. Observed 0.0 for all 24 hours on 1 January 2005, and a daily mean of about 68.8 MWh already on 30 September 2008. From local 18 November 2026 the published values are not credible as losses (daily mean about 49 000 MWh on 21 November and about 64 000 MWh on 26 November, every hour above gross consumption). Retain and flag. Do not rescale. The net-consumption formula is not usable on those hours |
| `GridLossDistributionMWh` | Distribution grid loss | MWh | number | Not a timestamp | Validation rule `> 0`. Null on sampled 2019 days. Non-null from local 1 January 2020, against a metadata start date of 1 January 2021. Inflated on 18–20 November 2026 (daily means about 325, 1 223, and 1 241 MWh), then back near 65–90 MWh from 21 November while transmission loss is not. Same retention rule as transmission loss |
| `GridLossInterconnectorsMWh` | Loss on interconnectors. Metadata: not included in gross consumption, because gross consumption is measured from the internal Danish connection point | MWh | number | Not a timestamp | Null in 2019 samples. Non-null from local 1 January 2020, against a metadata date of 1 January 2021. Stays on the order of a few MWh to a few tens of MWh on the late November 2026 hours where transmission loss does not |

## 2. Elspotprices

Discontinued hourly day-ahead spot prices. Primary key: `HourUTC`, `PriceArea`. Do not store these rows in the same table as `DayAheadPrices`.

**Historical availability.** Metadata `dataFrom` is `1999-07-01T00:00:00` (Danish local). Resolution PT1H. Update frequency `N/A`. No `dataTo` and no `lastDataUpdate`. Description: no longer updated; for data after 2025-09-30 see Day-Ahead Prices.

**Observed DK1 edges.** First row: `HourUTC` `1999-06-30T22:00:00`, `HourDK` `1999-07-01T00:00:00`. Last row: `HourUTC` `2025-09-30T21:00:00`, `HourDK` `2025-09-30T23:00:00`. The last hour was verified for DK1. SYSTEM ends earlier: last observed row `HourUTC` `2025-02-06T22:00:00`. Metadata: SYSTEM is unavailable from 7 February 2025. The last hour for other areas is **Pending verification**.

### 2.1 Timestamps

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `HourUTC` | Start of the delivery hour in UTC | None stated | datetime | Delivery interval start, UTC. Primary key, position 1. Canonical key | Same DST and API-bound conventions as settlement. The series ends, for DK1, at the hour starting 2025-09-30 21:00 UTC |
| `HourDK` | Start of the same hour in Danish local time | None stated | datetime | Delivery interval start, Europe/Copenhagen. Not a key | Repeats on the autumn transition. Both 02:00 hours on 27 October 2024 were returned, with different prices (82.230003 and 80.43 EUR/MWh) |

### 2.2 Identifiers

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `PriceArea` | Price area | None stated | string | Not a timestamp | Primary key, position 2. Validation rule: DK1, DK2, DE, SE3, SE4, NO2, SYSTEM. SYSTEM has no rows from 7 February 2025 |

### 2.3 Prices

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `SpotPriceEUR` | Day-ahead spot price in the price area | EUR per MWh | number | Not a timestamp | Native hourly price. Not defined on overlapping hours with `DayAheadPriceEUR`; for DK1 the series abut and do not overlap. Negatives and exact zeros occur. Lowest DK1 row returned by an ascending sort: −440.100006 EUR/MWh at `HourUTC` `2023-07-02T12:00:00`. A full-history null scan was not done |
| `SpotPriceDKK` | Day-ahead spot price in the price area | DKK per MWh | number | Not a timestamp | Metadata: from 1 February 2025, calculated from `SpotPriceEUR` and the Danmarks Nationalbank euro rate, and may differ from Danish prices published elsewhere. Before that date the construction is **Pending verification**. Not an independent clearing price from 1 February 2025. Sign follows EUR, including negatives and the exact zero on local 30 March 2025 07:00 |

## 3. DayAheadPrices

Quarter-hour day-ahead prices. Published primary key: `TimeUTC`, `TimeDK`, `PriceArea`. Native resolution is 15 minutes. An hourly EUR series is derived and is not a source field. The analytical table keeps every published column and enforces uniqueness of `TimeUTC` and `PriceArea` only. `TimeDK` remains stored. Two local timestamps for one UTC instant are both kept in the raw snapshot and are not both promoted.

**Historical availability.** Metadata `dataFrom` is `2025-10-01T00:00:00` (Danish local, not UTC). For data before that date the metadata points to `Elspotprices`. Metadata `dataTo` on the morning of 7 December 2026 was `2026-12-07T23:45:00`, matching the latest observed DK1 `TimeDK`. `dataTo` moves as new delivery days are published. Update frequency P1D. The comment says a call between 13:00 and 14:00 CET is enough to pick up the next day. That is after the auction. It is not a pre-gate forecast.

**Observed DK1 start.** `TimeUTC` `2025-09-30T22:00:00`, `TimeDK` `2025-10-01T00:00:00`, EUR 102.599998. The next stamps are 22:15, 22:30, and 22:45 UTC. Their mean is 91.5649985 EUR/MWh and equals none of the four quarters.

### 3.1 Timestamps

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `TimeUTC` | "From" timestamp of the delivery interval, UTC. Interval length is the dataset resolution, 15 minutes | None stated | datetime | Delivery interval start, UTC. Primary key, position 1. Canonical key | Not an hourly stamp. Four rows share one UTC hour after the join |
| `TimeDK` | "From" timestamp of the same interval, Danish local time | None stated | datetime | Delivery interval start, Europe/Copenhagen. Primary key, position 2 | Part of the key together with `TimeUTC`. Alone it is not unique: on 25 October 2026 each of 02:00, 02:15, 02:30, and 02:45 occurs twice. Spring local days have 92 quarters, not 96 |

### 3.2 Identifiers

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `PriceArea` | Price area | None stated | string | Not a timestamp | Primary key, position 3. Validation rule: DK1, DK2, DE, NO2, SE3, SE4. The prose description also names Finland. `PriceArea=FI` returned zero rows. DK1, DK2, DE, and NO2 returned at least one row. Live confirmation of SE3 and SE4 is **Pending verification** |

### 3.3 Prices

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `DayAheadPriceEUR` | Day-ahead price for the price area | EUR per MWh | number | Not a timestamp | Native quarter-hour clearing price. An hourly value is the arithmetic mean of four non-null quarters in the UTC hour, flagged when the hour is incomplete, and is not this field. Negatives and exact zeros occur (minimum −0.01 EUR/MWh on the two 2026 DST days that were read). Local 12–18 January 2026 had 672 DK1 quarters and no null EUR. That does not cover the rest of the history |
| `DayAheadPriceDKK` | Day-ahead price in DKK, calculated from the EUR price and the Nationalbank euro rate | DKK per MWh | number | Not a timestamp | A conversion for the whole series, not a second market observation. On local 1 October 2025 the DKK/EUR ratio is 7.4659 on every quarter |

## 4. Forecasts_Hour

Hourly wind and solar forecasts. Primary key: `HourUTC`, `PriceArea`, `ForecastType`. One row per key. No issue-time column on the day-ahead, intraday, 5-hour, or 1-hour horizons. No vintage archive.

**Historical availability.** Metadata `dataFrom` is `2019-10-31T00:00:00`. No `dataTo`. Update frequency PT5M. Observed DK1: the first rows on 31 October 2019 start at local 11:00 and have null `ForecastDayAhead`. Local 1 November 2019 has 24 hours and a non-null day-ahead column. Documented hole 12–16 April 2024 does not match the hourly DK1 extract one-for-one: 12 and 16 April are present with day-ahead values, 13 and 14 April have no rows, 15 April is partial and day-ahead is null. May 2026 offshore is partial (6 May present, 7 May absent, 8 May partial with null day-ahead). The 5-minute caution says offshore for 6–8 May 2026 will not be restored. The hourly caution does not mention May 2026.

Hourly numbers are built from `Forecasts_5Min` (MW) by the trapezoidal average documented in metadata. The forecast columns are labelled "MWh per hour". At this resolution that average equals MWh in the hour. It is not a sum of the 5-minute MW readings.

### 4.1 Timestamps

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `HourUTC` | Start of the hour the forecast refers to, UTC | None stated | datetime | Delivery interval start, UTC. Primary key, position 1. Not an issue time | A future `HourUTC` can be stored before that hour is delivered. The stamp still does not say when the forecast was published |
| `HourDK` | Start of the same delivery hour, Danish local time | None stated | datetime | Delivery interval start, Europe/Copenhagen. Not a key | Same DST behaviour as the other hourly datasets |
| `TimestampUTC` | UTC timestamp at which the current forecast was done | None stated | datetime | Issue time of `ForecastCurrent` only | Does not date `ForecastDayAhead`, `ForecastIntraday`, `Forecast5Hour`, or `Forecast1Hour`. On a completed hour it sits near delivery (example: local 15 June 2024 12:00:50 on the offshore noon row) |
| `TimestampDK` | Danish local timestamp at which the current forecast was done | None stated | datetime | Issue time of `ForecastCurrent` only | Same limitation |

### 4.2 Identifiers

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `PriceArea` | Price area | None stated | string | Not a timestamp | Primary key, position 2. Validation rule: DK1, DK2, DE, NO2, SE3, SE4 |
| `ForecastType` | Which series the row is. Metadata unit is the word "text". Description text: "Solar, Offshore Wind or Onshore wind" | text | string | Not a timestamp | Primary key, position 3. Observed DK1 values: `Offshore Wind`, `Onshore Wind`, `Solar`. The observed onshore label capitalises Wind. The metadata description does not. No other type was returned. No consumption type exists on this dataset |

### 4.3 Forecast variables

All five value columns are number, unit "MWh per hour", validation rule `> 0`. Stored zeros were observed, including day-ahead solar equal to 0 on 16 of 24 hours on 6 and 7 December 2026. The rule is not a hard constraint.

| Field | Description | Unit | Data type | Timestamp role | Known limitations |
| --- | --- | --- | --- | --- | --- |
| `ForecastDayAhead` | Forecast for the next day. Metadata schedule: published at 18:00 Danish time, generated at 17:50. The 5-minute text says values are updated close to 18:00 local time for the following day | MWh per hour | number | Not a timestamp. The row does not store an issue time | Prohibited in the 11:00 Europe/Copenhagen D-1 model. 18:00 D-1 is the documented publication schedule, stored separately from verified availability. It is not a verified timestamp for each stored row. On the morning of 7 December 2026, delivery day 8 December was absent at about 01:55 CET, and delivery day 7 December was already filled. Whether the value is revised after 18:00 is **Pending verification**. Null on the partial first day (31 October 2019) and on 15 April 2024 |
| `ForecastIntraday` | Metadata: "the forecast for the coming day at 6am Danish time zone. Also published at ENTSO-E" | MWh per hour | number | Not a timestamp. No issue time is stored | Observed already filled at 01:55 CET on the delivery day, so it is not withheld until 06:00. When it was first written is **Pending verification**. Nothing in the table places it before 11:00 on D-1. Null on part of 31 October and 1 November 2019 |
| `Forecast5Hour` | Forecast about five hours ahead. Released up to 15 minutes before the referred hour and updatable until one minute before, up to three times. Only one value is stored | MWh per hour | number | Not a timestamp | Near-delivery information. Null on hours beyond the horizon (16 of 24 offshore hours on 7 December, read at 01:55 CET). Metadata: no 5-hour solar forecast between 23:00 and 11:00, because solar is not updated from 18:00 to 06:00 |
| `Forecast1Hour` | Forecast about one hour ahead. Same release and update rule as the 5-hour column. Only one value is stored | MWh per hour | number | Not a timestamp | Near-delivery information. Null on 20 of 24 offshore hours on 7 December at 01:55 CET. The 1-hour solar comment says there is no 1-hour solar forecast between 19:00 and 07:00 |
| `ForecastCurrent` | Forecast for the current time | MWh per hour | number | Not a timestamp. Its issue time is `TimestampUTC` / `TimestampDK` | On future hours in the 7 December snapshot it equalled `ForecastIntraday`. On the completed day 15 June 2024 it equalled `ForecastDayAhead` on 0 of 72 type-hours. It is a later forecast, not a copy of the day-ahead column |

### 4.4 Category notes that are not extra columns

These limits sit in the dataset text. They change what the three `ForecastType` values mean.

| ForecastType | Metadata scope | Must not be equated with |
| --- | --- | --- |
| `Offshore Wind` | Parks with capacity above 100 MW. In the 5-minute text, "offshore" refers to the substation in system operation, not the turbine location used in energy statistics. Thor is excluded. Comparison with actual generation is described as meaningful for total wind | `OffshoreWindLt100MW_MWh` and `OffshoreWindGe100MW_MWh` |
| `Onshore Wind` | Onshore wind, plus offshore parks below 100 MW | `OnshoreWindLt50kW_MWh` and `OnshoreWindGe50kW_MWh` |
| `Solar` | Solar. Not updated between 18:00 and 06:00 | The three settlement size columns and `SolarPowerSelfConMWh` |

## 5. Derived quantities that are not source fields

Listed so they are not mistaken for Energinet columns.

| Derived quantity | What it is | What it is not |
| --- | --- | --- |
| Hourly EUR price after 2025-09-30 21:00 UTC | Arithmetic mean of four non-null `DayAheadPriceEUR` values in the UTC hour, with an incomplete-hour flag. Quarters are kept | A source field. A price that was cleared for the hour. A join on Danish local labels |
| Grid-delivered generation | Sum of settlement production columns excluding the two self-consumption columns, only where those columns mean grid delivery | Valid before local 1 January 2020, when all solar sits in `SolarPowerSelfConMWh`. A complete domestic generation partition |
| Residual load | A defined load measure minus a defined wind measure minus a defined solar measure. The measures have to be chosen and documented | An Energinet column. The Nord Pool bid stack |
| Settlement vintage | Not available. A re-download replaces the row. `retrieved_at` on a stored extract is a warehouse attribute | A source column |

## 6. Fields that were searched for and not found

| Looked for | Result |
| --- | --- |
| Electricity consumption or load forecast | Not among the 100 datasets returned by `GET /meta/dataset`. Whether that list is complete is **Pending verification** |
| Issue timestamp for `ForecastDayAhead` | Not a column. The 18:00 Danish publication time is metadata text |
| Revision or vintage identifier on settlement | Not a column. `GenerationProdTypeExchange` has a `Version` field, but version is not part of its key and only the current "best" version is stored. That dataset is not one of the four |
| Quality-flag column on the four datasets | None. Zeros, nulls, negatives, and the November 2026 loss values are ordinary numbers in the value columns |
