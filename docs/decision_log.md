# DK1 engineering and economic decision log

Decisions taken from the Phase 1A Energinet audit of 7 December 2026. Evidence is the metadata and the API observations recorded in `docs/data_source_audit.md` and `docs/data_dictionary.md`. A decision marked Provisional or Open is not a settled fact about the market.

## DEC-001

- **ID.** DEC-001
- **Date.** 7 December 2026
- **Decision.** Separate physical and price hierarchies. Electricity prices never enter the physical reconciliation matrix.
- **Evidence.** Settlement volumes are MWh and are additive under the gross-consumption identity on the windows that were inspected. `SpotPriceEUR` and `DayAheadPriceEUR` are EUR per MWh. They are not energy. Negative prices occur, including −440.10 EUR/MWh. A price cannot be a bottom-level series in a generation summing matrix.
- **Economic/technical rationale.** Hierarchical reconciliation (`BottomUp`, `MinTrace`) requires a summing matrix of physical quantities. A price is non-additive: the price of total generation is not the sum of technology prices. Putting EUR/MWh into that matrix would make coherence meaningless and would mix units. The price model is a separate track that may use reconciled volumes as inputs. It does not share their matrix.
- **Consequences.** The physical hierarchy contains only verified generation categories. Price forecasts, spot prices, and day-ahead prices stay in their own tables and models. A coherence test is `y_hat = S @ b_hat` on MWh, with no price column in `S`. Forecast reconciliation keeps a strict mathematical tolerance of 1e-6, applied to `sum(bottom_level_forecasts) − total_generation_forecast` and to `y_hat − S @ b_hat`. That tolerance is not used to judge published settlement. The largest observed source discrepancy is 0.000229 MWh. Source-accounting checks use a separate tolerance.
- **Status.** Accepted

## DEC-002

- **ID.** DEC-002
- **Date.** 7 December 2026
- **Decision.** Preserve native price resolutions. Keep hourly `Elspotprices` and quarter-hour `DayAheadPrices` in separate tables. Build an hourly average only as a derived series.
- **Evidence.** `Elspotprices` is PT1H, fields `HourUTC`, `HourDK`, `PriceArea`, `SpotPriceEUR`, `SpotPriceDKK`. The last observed DK1 hour starts at 2025-09-30 21:00 UTC (local 23:00). `DayAheadPrices` is PT15M, fields `TimeUTC`, `TimeDK`, `PriceArea`, `DayAheadPriceEUR`, `DayAheadPriceDKK`. The first observed DK1 quarter starts at 2025-09-30 22:00 UTC (local 1 October 2025 00:00). The intervals abut for DK1. They do not overlap. The four EUR quarters of the first DayAhead hour average 91.5649985, which equals none of the quarters (102.599998, 92.239998, 86.029999, 85.389999).
- **Economic/technical rationale.** The market time unit changed. The quarter-hour price is the cleared price. An hourly number after 30 September 2025 is a statistic, not a cleared hourly price. Collapsing the history into one column would hide that change and would force a choice (first quarter, last quarter, or mean) that the source does not make. The canonical modelling frequency is hourly, so the derived series is the arithmetic mean of four non-null EUR quarters in the UTC hour, with an incomplete-hour flag, no interpolation, and the original quarters retained.
- **Consequences.** Two source tables. One derived hourly EUR series from 2025-09-30 22:00 UTC onward, grouped by UTC. DST days keep 23 or 25 hours, and quarter-hour DST days keep 92 or 100 quarters. DKK is not used as a second price. The same edge was not verified for every price area; the derived series is specified for DK1.
- **Status.** Accepted

## DEC-003

- **ID.** DEC-003
- **Date.** 7 December 2026
- **Decision.** UTC is the canonical time key. Every internal delivery timestamp is timezone-aware UTC. Europe/Copenhagen is the display timezone.
- **Evidence.** Primary keys are `HourUTC` on settlement, Elspot, and forecasts, and `TimeUTC` together with `TimeDK` and `PriceArea` on DayAhead. JSON timestamps carry no offset; the column name carries the zone. API `start` and `end` are Danish local time even when the stored key is UTC. A request for local 2026-11-27 00:00–01:00 returned `HourUTC` `2026-11-26T23:00:00`. Autumn days repeat a local hour: settlement 25 October 2026 has 25 hours and two different gross-consumption values at local 02:00; DayAhead has 100 quarters and two different prices at local 02:00. Spring days omit an hour: 23 settlement hours on 29 March 2026, 92 DayAhead quarters. Elspot 27 October 2024 keeps both 02:00 hours at different prices.
- **Economic/technical rationale.** A Danish local timestamp is not unique across the year. Deduplicating on `HourDK` or `TimeDK` deletes a real delivery interval in October and cannot represent March. UTC interval starts are unique in every sample. Display in Europe/Copenhagen is what a trader reads; it is applied at the boundary, not stored as the key.
- **Consequences.** Warehouse keys are timezone-aware UTC. `HourDK` and `TimeDK` are kept as attributes. DST is tested, not assumed away. Naive local timestamps are never used to drop duplicates. Conversion happens only at the API boundary and at the display boundary.
- **Status.** Accepted

## DEC-004

- **ID.** DEC-004
- **Date.** 7 December 2026
- **Decision.** Do not assume a complete generation hierarchy. Reconcile only categories that the source evidence shows are mutually exclusive.
- **Evidence.** The settlement columns do not mean the same thing from 2005 through 2026. Before local 1 January 2020, all sampled solar energy sits in `SolarPowerSelfConMWh` and the size columns are zero. Commercial power, distribution loss, and interconnector loss appear in the current extract at local 1 January 2020, not at the 2021 date in the dataset comment. Metadata says some historical hydro is included in local power; hydro is also its own column from at least 1 January 2005, and the overlap in MWh was not measured. `UnknownProdMWh` is energy without a technology. Commercial self-consumption overlaps solar self-consumption by an unknown amount and becomes null at 2026-09-01 00:00 UTC. Forecast types use a different cut: offshore means parks above 100 MW, smaller offshore is inside onshore, and Thor is excluded.
- **Economic/technical rationale.** A summing matrix that adds overlapping or redefined categories will reconcile a quantity the market did not produce. Coherence would then be an artefact of the matrix. The honest hierarchy is the one whose bottom level is additive inside a stated regime, with breaks modelled as regime changes rather than as one stack of technologies.
- **Consequences.** No single 2005–2026 generation partition is claimed. Reconciliation waits on a verified, non-overlapping subset, documented per regime. Unknown production stays visible. Forecast series are not joined to settlement categories on the type name. Hydro-plus-local is not treated as a clean sum until the overlap is mapped.
- **Status.** Accepted

## DEC-005

- **ID.** DEC-005
- **Date.** 7 December 2026
- **Decision.** `GrossConsumptionMWh` is a balance-derived quantity. It is not interpreted automatically as independent measured demand.
- **Evidence.** Metadata defines it as the sum of all production, including self-consumption, plus the sum of exchange. On every inspected window the published value matched that sum when null addends were omitted. The largest absolute gap was 0.000229 MWh, on 31 December 2019. The latest five hours closed at 0.0. Metadata also says the series includes commercial self-consumption, is higher than gross consumption in `GenerationProdTypeExchange` for that reason, overlaps solar self-consumption, and should be excluded from "total consumption". `PowerToHeatMWh` is already inside the sum. Interconnector loss is outside it. The identity was not tested on every hour since 2005.
- **Economic/technical rationale.** Residual load needs a defined load concept. Signed net imports belong in a consumption balance. Gross consumption is production, including self-consumption, plus signed exchange, and that treatment of trade is economically legitimate. The limitation is accounting dependence, self-consumption overlap, and historical comparability. The series is the published identity, not an independent demand meter. Commercial self-consumption overlaps solar self-consumption by an unknown amount. The published definition is not comparable across the whole sample, because of the local 1 January 2020 classification break and the end of commercial self-consumption at 2026-09-01 00:00 UTC.
- **Consequences.** Load for residual-load work is a documented rearrangement of the identity, not the raw column. Signed exchanges remain inside the consumption balance and remain outside any domestic generation total. Null self-consumption is not filled with zero. The 0.000229 MWh gap is the largest inspected source discrepancy. It is not a universal identity. A source-accounting tolerance is configurable and is set from the documented numerical precision of these MWh series, including that 0.000229 MWh discrepancy. It is not the 1e-6 forecast-reconciliation tolerance.
- **Status.** Accepted

## DEC-006

- **ID.** DEC-006
- **Date.** 7 December 2026
- **Decision.** Separate ex-post analysis from operational forecasting. Realised settlement observations belong to ex-post analysis unless historical availability at the forecast origin can be established.
- **Evidence.** Settlement is published with a 9–15 day delay. Measurement data may be updated for up to two years. There is no revision identifier. A download on 7 December 2026 is the latest publication, not the publication that existed on a historical morning. DataHub 3.0 changes the method for dates from 2026-09-01, and commercial self-consumption is null from 2026-09-01 00:00 UTC. News item 154 says affected series may be backfilled to 17 September 2026.
- **Economic/technical rationale.** A backtest that uses the latest settled MWh as if it had been known at 11:00 on D-1 is not an operational backtest. Settlement is the right source for ex-post questions: what was produced, how the balance closed, how prices lined up with residual load after the fact. It is the wrong source for a predictor unless a point-in-time vintage is in hand. None was found.
- **Consequences.** Two modelling tracks stay labelled. Track A uses realised settlement, exchanges, and prices and is called ex-post. Track B uses only information available at the origin. A revised-settlement backtest is not presented as a point-in-time operational backtest. Re-pulls of settlement store `retrieved_at`, because the source row has no vintage.
- **Status.** Accepted

## DEC-007

- **ID.** DEC-007
- **Date.** 7 December 2026
- **Decision.** Enforce point-in-time forecasting. Every operational predictor must have been available at the forecast origin.
- **Evidence.** The project rule, confirmed against the sources: realised delivery-day generation, consumption, renewable output, and interconnector flows are outcomes, not predictors. Settlement has no vintage. `Forecasts_Hour` stores one row per delivery hour and type. `TimestampUTC` dates `ForecastCurrent` only. The 5-hour and 1-hour columns are updated until one minute before delivery, and only the latest value is kept. Actual exchange columns are signed market outcomes.
- **Economic/technical rationale.** A day-ahead price is formed from information the market had before gate closure. A feature that arrives later, including a forecast revised after the origin, leaks the answer into the model. Chronological validation does not fix a feature that was not knowable. The operational origin used here is 11:00 Europe/Copenhagen on D-1, before the 12:00 gate.
- **Consequences.** Every operational feature carries `forecast_origin_at`, `delivery_time_utc`, `feature_available_at`, `source_dataset`, and `data_vintage`, plus `forecast_issued_at` when the source has one. The rule is `feature_available_at <= forecast_origin_at`. Forbidden inputs stay forbidden: delivery-day settlement, delivery-day exchanges, prices published after the origin, and forecasts issued after the origin. Published interconnector capacity is usable only if its publication time precedes the origin. That publication time was not established in this audit.
- **Status.** Accepted

## DEC-008

- **ID.** DEC-008
- **Date.** 7 December 2026
- **Decision.** `ForecastDayAhead` stays out of the 11:00 Europe/Copenhagen D-1 model. The 18:00 D-1 clock is the documented publication schedule, not a verified availability time for each stored row.
- **Evidence.** Metadata: `ForecastDayAhead` is published at 18:00 Danish time and generated at 17:50. The 5-minute text says the values are updated close to 18:00 for the following day. The column has no issue timestamp. `TimestampUTC` dates `ForecastCurrent` only. The audit did not observe the 18:00 release, and it did not establish when each historical day-ahead value was first written. A DK1 request for local 6 December 00:00 through 9 December 00:00 returned delivery days 6 and 7 only. Day 8 December was absent. The latest `ForecastCurrent` stamp in that extract is `2026-12-07T00:55:22` (01:55 CET). `ForecastDayAhead` for 7 December was already filled. On the completed day 15 June 2024 the day-ahead column differs from `ForecastCurrent` on every type-hour, so the column is retained, but it is still one number per hour. There is no D-2 column and no vintage key. The catalog search did not find a consumption forecast. `ForecastIntraday` was already filled for 7 December in that extract; its first-write time is not stored.
- **Economic/technical rationale.** The documented schedule, 18:00 on D-1, is after the 11:00 origin and after the 12:00 gate. Nothing in the stored row verifies that a historical value became available at that clock, or earlier. Copying 18:00 into `feature_available_at` would present a schedule as a point-in-time fact. The intraday, 5-hour, 1-hour, and current columns are later still, and only the current column has an issue stamp. Forecast categories also do not match settlement categories.
- **Consequences.** `ForecastDayAhead` is prohibited in the 11:00 D-1 model. The metadata schedule is stored separately, as the scheduled publication time: 18:00 Europe/Copenhagen on the previous local day. `feature_available_at` is reserved for availability that has been verified for that observation. It is not filled from the schedule. No consumption, offshore, onshore, or solar forecast usable at 11:00 D-1 was identified. The limitation is documented rather than filled with a manufactured vintage. A later source with a real pre-gate issue time can be added when its metadata has been inspected.
- **Status.** Accepted

## DEC-009

- **ID.** DEC-009
- **Date.** 7 December 2026
- **Decision.** Preserve suspicious source observations. Do not silently correct, clip, or delete anomalous loss observations.
- **Evidence.** DK1 `GridLossTransmissionMWh` daily means are about 75–80 MWh on 16–17 November 2026, with no hour above gross consumption. On 18 November the transmission range reaches 454 MWh and the distribution mean rises to about 325 MWh. On 19–20 November both columns are inflated (transmission means about 839 and 687 MWh, distribution means about 1 223 and 1 241 MWh). From 21 through 26 November every hour has transmission loss above gross consumption, with daily means about 49 000 MWh on 21 November and about 64 000 MWh on 26 November, while distribution loss returns to about 65–90 MWh. Gross consumption on the sampled late hours stays near 3 000–3 500 MWh. The loss columns are not addends of gross consumption. The five latest DK1 hours, on the evening of 26 November and at local midnight starting 27 November, still closed. The extract that measured the daily loss means did not include the production columns, so the identity was not retested on every hour of 18–26 November. Dividing the 21 November transmission column by 1 000 would look plausible for that day and would not repair 18–20 November. September through early November, after the DataHub method change, still looked ordinary.
- **Economic/technical rationale.** The values are what Energinet published. A silent rescale, clip, or deletion would invent a series and would hide a break that may be corrected upstream. Net consumption, defined by Energinet as gross minus transmission loss minus distribution loss, is not a usable economic quantity on these hours. The gross balance is unaffected and can still be used, with the loss columns flagged beside it.
- **Consequences.** Raw records keep the published numbers from local 18 November 2026 onward. A quarantine flag marks them for revalidation against a later publication. No divide-by-1 000, no clip at gross consumption, no replacement with a neighbour. Economic calculations that need a loss figure do not use this window until the revalidation is done. The break is an open data-quality item, not a permanent correction.
- **Status.** Accepted

## DEC-010

- **ID.** DEC-010
- **Date.** 7 December 2026
- **Decision.** A reduced-form merit-order interpretation. An empirical relationship between price and residual load is not the Nord Pool bid stack and is not a causal dispatch model.
- **Evidence.** The audit establishes the ingredients and their limits, not a fitted curve. Residual load has to be defined from a balance identity, not read from a demand column. Prices include large negatives, so the relationship is not a classical upward-only stack. DK1 prices also depend on cross-border capacity, neighbouring zones, fuels, carbon, thermal availability, hydro, and congestion. None of those is identified by the settlement identity. The price series itself changes market time unit on 1 October 2025.
- **Economic/technical rationale.** Traders and economists will read a price-versus-residual-load plot as a supply curve if it is not labelled. It is a conditional historical relationship. It omits the coupling variables above. It has no standing outside the residual-load values seen in the training window. Monotonicity is an economic hypothesis, not a property to impose before it is tested.
- **Consequences.** Charts and model cards say "reduced-form empirical merit-order proxy". They do not say "Nord Pool supply curve". Extrapolation outside the training support is marked. Negative prices are retained. Scenario shocks are labelled as sensitivities of that proxy. They are not plant-level dispatch. An offshore reduction and a load increase are percentage shocks on MWh series. A thermal outage stated as Q MW is converted to interval energy before it is added. When residual load is in MWh, the addend is Q × Δt, with Δt the interval length in hours. On the hourly series Δt = 1, so the addend is Q MWh. On a quarter-hour series Δt = 0.25. MW is not added to MWh.
- **Status.** Accepted

## DEC-011

- **ID.** DEC-011
- **Date.** 7 December 2026
- **Decision.** Treat DKK prices as a Nationalbank conversion of the EUR price, not as a second market observation, wherever the source says so.
- **Evidence.** `DayAheadPriceDKK` is documented as the EUR price times the Danmarks Nationalbank euro rate for the whole series. On local 1 October 2025 the ratio is 7.4659 on every quarter. `SpotPriceDKK` is documented as that calculation from 1 February 2025. The last Elspot hour has ratio 7.464. The first Elspot hour, in 1999, has ratio 7.427. The metadata does not state the pre-2025 Elspot formula.
- **Economic/technical rationale.** Two columns that differ by a daily FX rate are one price. Modelling both as independent outcomes double-counts the same clearing. EUR/MWh is the canonical unit.
- **Consequences.** The modelling series is EUR. DKK is stored because it is in the source, and it is not a feature alongside EUR. Elspot DKK before 1 February 2025 stays in the table and is not described as a documented Nationalbank conversion until the construction is verified.
- **Status.** Accepted for all of `DayAheadPrices` and for `Elspotprices` from 1 February 2025. Provisional for `SpotPriceDKK` before 1 February 2025.

## DEC-012

- **ID.** DEC-012
- **Date.** 7 December 2026
- **Decision.** A null is not a zero. Stored zeros are kept as zeros. Missing prices are not interpolated.
- **Evidence.** Metadata says some zeros should actually be null, and says so explicitly for transmission loss before the loss series. Observed 0.0 transmission loss on every hour of 1 January 2005, versus null commercial power on the same day. `ExchangeGB_MWh` is null through at least 2 January 2021. `ExchangeNL_MWh` is 0.0 for entire sample days and large on others. `LocalPowerSelfConMWh` is 0.0 on 15 June 2019 and null from 2026-09-01 00:00 UTC. `SolarPowerSelfConMWh` contains negatives, so a "missing" solar residual is not the same object as a zero. Forecast columns contain numeric zeros that violate the `> 0` validation rule. Price windows that were fully counted had no nulls; that is not a licence to fill gaps that were not searched.
- **Economic/technical rationale.** Replacing a null addend with zero does not change a sum that already omits nulls. The inspected identity did that and matched published `GrossConsumptionMWh`. The damage is the lost distinction. A null can mean the series is missing or not yet published. A stored 0.0 can mean a genuine zero flow. After the replacement those states are the same number. The same distinction applies to a price: interpolation of a missing electricity price invents a clearing, which matters when prices are negative or when a quarter is missing from an hourly mean.
- **Consequences.** Nulls stay null in the raw store. The 2005 transmission-loss zeros are flagged as "metadata says this zero means null", not rewritten. An hourly price with fewer than four quarters is flagged incomplete and left incomplete. Negative prices and negative solar residuals are kept.
- **Status.** Accepted

## DEC-013

- **ID.** DEC-013
- **Date.** 7 December 2026
- **Decision.** API `start` and `end` are Danish local times. `end` is exclusive. Pagination uses `offset` and a bounded `limit`. `total` is not treated as the population size.
- **Evidence.** The API guide states the local-time bounds, inclusive start, and exclusive end. A request `start=2026-11-27T00:00&end=2026-11-27T01:00` on settlement returned one DK1 row, `HourDK` `2026-11-27T00:00:00`, `HourUTC` `2026-11-26T23:00:00`. A six-hour Elspot request with `limit=2` returned `total: 2`. The guide's own examples show `total` equal to `limit`. The guide states that `limit=0` returns all rows. HTTP 429 returns `Retry-After` and a wait message. Dataset calls made on 7 December 2026 were rate-limited; metadata calls were not a substitute for ignoring that limit.
- **Economic/technical rationale.** Reading the bounds as UTC pulls the wrong hour in winter and the wrong two hours in summer, including the wrong side of the price join and the wrong side of a DST transition. An arbitrary UTC bound has a further problem. On 25 October 2026 the local hour 02:00 occurs twice, at 00:00 UTC and at 01:00 UTC, with different settlement quantities and different DayAhead prices. A UTC instant inside that repeated hour converts to a local timestamp that also names the other occurrence. On 29 March 2026 the local hour 02:00 does not exist, so a UTC bound that lands there has no local timestamp to send. Reading `total` as the match count stops pagination early. `limit=0` on a full history is an unbounded download. A short `Retry-After` sleep that ignores the stated wait extends the block.
- **Consequences.** Requests use complete Danish local calendar-day windows. `end` stays exclusive. Rows are then filtered on the exact UTC key. Arbitrary UTC instants are not converted into `start` and `end`. Pages use a bounded `limit` and `offset` until a short page. HTTP 429 waits at least the stated `Retry-After`. `limit=0` is not used for historical loads. The `RemainingCalls` response header was 0 of 1 on successful dataset calls and is not used as a budget.
- **Status.** Accepted

## DEC-014

- **ID.** DEC-014
- **Date.** 7 December 2026
- **Decision.** Forecast offshore, onshore, and solar are not the settlement offshore, onshore, and solar categories.
- **Evidence.** Metadata on `Forecasts_Hour`: offshore wind is parks above 100 MW; smaller offshore parks are included in onshore wind; Thor is not included. The 5-minute metadata adds that system-operation "offshore" refers to the substation, that energy statistics use the turbine location, and that comparison with actual generation is only meaningful for total wind. Settlement has two offshore columns split at 100 MW, two onshore columns split at 50 kW, and four solar columns whose meaning changes in 2020. On the hour starting 2026-11-26 23:00 UTC, settlement offshore sums to 204.30 MWh and `GenerationProdTypeExchange` offshore is 125.69 MWh, which is a third classification. That generation dataset is not a forecast.
- **Economic/technical rationale.** Scoring a settlement category against a forecast type with the same everyday name measures a definition gap, not forecast error. Using the forecast as if it were the settlement series would put the wrong megawatt-hours into residual load.
- **Consequences.** Joins are explicit about which definition is in use. Forecast evaluation against settlement waits on a mapping that respects the 100 MW cut, the substation definition, Thor, and the solar break. No such mapping is claimed from this audit.
- **Status.** Accepted

## DEC-015

- **ID.** DEC-015
- **Date.** 7 December 2026
- **Decision.** Settlement has no point-in-time vintage identifier. Each extract stores the time it was retrieved, and later extracts do not overwrite that history inside the raw store.
- **Evidence.** The settlement primary key is `HourUTC`, `PriceArea` only. The comment says data may be updated for up to two years, are normally about 99 percent correct after 15 days and 99.9 percent after three months, and should be re-requested for about six months once a month. The same comment also says the last update is normally after three months. Both horizons are in the text. `GenerationProdTypeExchange` has Initial, Preliminary, and Final versions, and version is not part of its key, so only the current version is kept. That is a different dataset and still not a historical vintage.
- **Economic/technical rationale.** Without a stored retrieval time, a re-pull destroys the only evidence of how a revision moved. Ex-post work can use the latest publication. Operational work cannot reconstruct what was knowable on a past morning from the latest row. Keeping retrievals is what makes the revision question answerable. The audit itself has only one retrieval, so revision magnitudes are still open.
- **Consequences.** Raw settlement records are immutable per retrieval. The warehouse attribute is `retrieved_at`, which is not an Energinet column. A corrected loss publication, if Energinet issues one, arrives as a new retrieval and does not erase the 18 November 2026 values already stored. Ordinary tests do not need the live API.
- **Status.** Accepted

## Open items that are not yet decisions

The audit left the following unresolved. They are tracked in section G of `docs/data_source_audit.md`. They are not decisions, because the evidence does not yet support a rule.

- The MWh overlap between commercial self-consumption and solar self-consumption.
- The dates and MWh of hydro still inside `LocalPowerMWh`.
- The first non-null hour of `ExchangeGB_MWh`.
- The construction of `SpotPriceDKK` before 1 February 2025.
- Whether every price area shares the DK1 price-join edge.
- Whether SE3 and SE4 are present in `DayAheadPrices`.
- Whether the 100-dataset catalog response is complete.
- Whether `ForecastDayAhead` is rewritten after 18:00, and when `ForecastIntraday` is first written.
- The timezone of `lastDataUpdate` and `lastMetadataUpdate`.
- What the DataHub method change altered beyond the end of commercial self-consumption.
- The cause of the loss break from 18 November 2026, and whether a later publication replaces it.
- The size of settlement revisions.
- Thor's MWh inside settlement offshore wind.
- A full-history scan of gaps, duplicate keys, and null prices.
- The first non-zero transmission-loss hour near October 2008.
- The source of the nighttime solar values on 27 November 2026.
