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

## DEC-016

- **ID.** DEC-016
- **Date.** 7 December 2026
- **Decision.** Phase 1B uses one dependency workflow: `uv`, `pyproject.toml`, and `uv.lock`, on Python 3.12. The installed environment is the project virtualenv created by `uv sync --all-groups`.
- **Evidence.** The Phase 1B scope needs HTTPX, pandas, NumPy, DuckDB, PyArrow, Pydantic, pytest, and Ruff. It does not need StatsForecast, HierarchicalForecast, LightGBM, FastAPI, or a frontend toolchain.
- **Economic/technical rationale.** A single lockfile makes a fresh environment reproduce the same package versions. Mixing pip-tools, Poetry, and uv would make the install instructions ambiguous.
- **Consequences.** Installation, tests, and the `dk1` command are documented as `uv` commands. Modelling and frontend dependencies are not installed.
- **Status.** Accepted

## DEC-017

- **ID.** DEC-017
- **Date.** 7 December 2026
- **Decision.** The default source-accounting tolerance is 0.001 MWh. It is configurable. It is not the 1e-6 forecast-reconciliation tolerance. A discrepancy inside the tolerance is stored as calculated and is not replaced with zero.
- **Evidence.** The Phase 1A audit's largest absolute gap on inspected windows was 0.000229 MWh. The live settlement window for local 26–27 November 2026 closed with absolute gaps no larger than about 9e-13 MWh after omitting the null commercial-self-consumption addend.
- **Economic/technical rationale.** Published MWh values carry a coarser numerical residue than a forecast coherence identity. Using 1e-6 would flag the audited 0.000229 MWh gap as a broken balance. Using zero as the stored discrepancy would hide that residue.
- **Consequences.** `DK1_ACCOUNTING_TOLERANCE_MWH` and `dk1 transform --accounting-tolerance` override the default. Status `closed` means every addend was present and the gap is within tolerance. Status `closed_with_omissions` means the same numerical result after null addends were left out. The omission text states that this is not evidence the missing flow was zero.
- **Status.** Accepted

## DEC-018

- **ID.** DEC-018
- **Date.** 7 December 2026
- **Decision.** Each retrieval writes a new raw Parquet snapshot and manifest. Analytical tables keep the latest successfully promoted retrieval for each source key. An incomplete or failed retrieval is not promoted. `dk1 rebuild` reconstructs the analytical tables from complete local snapshots only.
- **Evidence.** Settlement has no vintage column (DEC-015). The implementation stores `retrieved_at`, the request parameters, the metadata hash, and `lastMetadataUpdate` as returned. `lastMetadataUpdate` is still an unzoned source string.
- **Economic/technical rationale.** A revised settlement hour must not destroy the earlier download. A pagination failure, a retry-budget stop, or a schema rejection must not be recorded as a complete success and must not replace the current analytical rows.
- **Consequences.** Raw files live under `data/raw/{dataset}/{batch_id}/`. Manifest status is `complete` or `incomplete`. Rebuild ignores incomplete snapshots. `retrieved_at` is not a publication time and is not written into a forecast availability field.
- **Status.** Accepted

## DEC-019

- **ID.** DEC-019
- **Date.** 7 December 2026
- **Decision.** Separate routine updates from settlement revision refresh. Do not poll discontinued Elspotprices once a requested Danish-local window has been promoted.
- **Evidence.** Settlement metadata recommends a monthly re-pull of about six months and also describes a 9–15 day publication delay. Elspotprices is discontinued after 30 September 2025. Day-ahead prices and hourly forecasts continue to be published for upcoming delivery days.
- **Economic/technical rationale.** A 21-day incremental pull picks up the publication delay. It does not satisfy the longer revision horizon. Repeating a finished Elspot download spends rate limit on a series that the source says is no longer updated.
- **Consequences.** Settlement `--incremental` requests the previous 21 Danish local days and stops at the current local date, exclusive. `--revision-months`, default 6, is settlement-only and is a different window. Day-ahead and forecast routine windows look back 3 local days and extend through the next delivery day. `--refresh-days` is an explicit recent re-download. Elspot `--incremental` and `--refresh-days` make no request. A promoted Elspot window is skipped unless `--force` is set. Historical requests are split into chunks of 7 local days. `limit=0` is rejected.
- **Status.** Accepted

## DEC-020

- **ID.** DEC-020
- **Date.** 7 December 2026
- **Decision.** Keep the DK1 price transition used by the derived hourly series: the final Elspot hour starts at 2025-09-30 21:00 UTC, and the first DayAhead quarter starts at 2025-09-30 22:00 UTC. The hourly value after the transition is the arithmetic mean of the quarters at minutes 00, 15, 30, and 45. It is a time average, not a volume-weighted price.
- **Evidence.** A bounded Elspot request on 7 December 2026 for Danish-local 30 September 22:00 inclusive to 1 October 02:00 exclusive returned only `HourUTC` 20:00 and 21:00, the latter at 92.540001 EUR/MWh. The later ingest of local 29–30 September promoted 48 hourly rows ending at 2025-09-30 21:00 UTC with that same price. The DayAhead ingest of local 1–2 October promoted 192 quarters beginning at 2025-09-30 22:00 UTC. The first four EUR prices were 102.599998, 92.239998, 86.029999, and 85.389999. Their stored hourly mean is 91.5649985, which equals none of the four quarters. All 96 derived hours in the two windows were complete. Metadata column names and types were unchanged. `lastMetadataUpdate` matched the morning audit.
- **Economic/technical rationale.** The live window reproduces the audited edge. There is no overlapping DK1 delivery interval and no missing hour between the two series in this window. An incomplete quarter hour must stay missing rather than be interpolated, including when four records exist but their timestamps are duplicated or off the quarter grid.
- **Consequences.** `price_hour_eur` records the source dataset, native resolution, delivery timestamp, quarter count, and completeness. Native rows stay in `elspot_hour` and `dayahead_quarter`. Negative and zero prices are retained. Hours outside the verified edge are not mixed into the other series.
- **Status.** Accepted

## DEC-021

- **ID.** DEC-021
- **Date.** 7 December 2026
- **Decision.** `ForecastDayAhead` is stored and is rejected as a feature for the 11:00 Europe/Copenhagen D-1 origin. `TimestampUTC` is stored as the issue time of `ForecastCurrent` only. Verified historical availability stays unknown. Quality flags on loss fields do not invalidate generation or prices.
- **Evidence.** The schedule remains the metadata text, 18:00 Europe/Copenhagen on D-1. The live forecast ingest of local 6–7 December 2026 promoted 144 DK1 rows, three forecast types, with `day_ahead_eligible_11h_d1` false on every row and verified availability null. Solar day-ahead was the stored number 0 on 32 type-hours. Those zeros were kept. The column has no issue timestamp.
- **Economic/technical rationale.** Writing the 18:00 schedule into a verified-availability column would present a publication plan as a point-in-time fact. Copying `TimestampUTC` onto `ForecastDayAhead` would date the wrong column. A loss anomaly is not evidence that the same hour's generation or price is invalid.
- **Consequences.** The warehouse keeps the schedule string, a null verified-availability field, and the parsed current-forecast issue time on its own column. `require_pre_gate_feature("ForecastDayAhead")` raises. No prediction model is implemented. Classification labels for the 1 January 2020 solar and commercial change say that the boundary is the observed adjacent-day sample, not a proven start for every hour.
- **Status.** Accepted

## DEC-022

- **ID.** DEC-022
- **Date.** 7 December 2026
- **Decision.** Pagination stops on an empty or short page, a repeated page, a page that makes no progress, a duplicate or conflicting source key, or the maximum-page guard. The response field `total` is not the stop condition. HTTP 429 is never an empty dataset. A `Retry-After` that exceeds the remaining retry budget stops the request.
- **Evidence.** Phase 1A observed `total` equal to `limit`. On 7 December 2026 a five-row Elspot request with `limit=5` returned `total` 2. The later one-page ingests returned `total` equal to the match count: 48, 192, 48, and 144, each below `limit` 500. Both behaviours occur. The client stopped because the page was short.
- **Economic/technical rationale.** Treating `total` as the population size would stop early when it only echoes the page, and would also be unnecessary when it happens to equal the match count. A rate-limit body that contains an empty `records` array is not a successful empty extract.
- **Consequences.** Requests are sequential, with a default two-second gap. Permanent HTTP 4xx responses are not retried. Transient HTTP 5xx responses use bounded exponential backoff with jitter. Incomplete ingestion returns a non-zero exit code and does not promote the batch.
- **Status.** Accepted

## DEC-023

- **ID.** DEC-023
- **Date.** 7 December 2026
- **Decision.** Keep the suspicious-loss flag from local 18 November 2026, and do not treat the afternoon retrieval on 7 December 2026 as a correction of the morning audit. Keep the published numbers. The nighttime solar screen remains an engineering flag, not an Energinet rule.
- **Evidence.** For local 26–27 November 2026 this retrieval stored `GridLossTransmissionMWh` from 320.392399 to 724.992552 and `GridLossDistributionMWh` from 101.176302 to 154.621735. Gross consumption was 2744.196064 to 3793.127102. No hour had transmission loss above gross consumption. The morning audit, on local 26 November, recorded a transmission range of about 55,363 to 70,799 MWh and a distribution mean of about 90.5 MWh. The two retrievals do not describe the same transmission magnitudes. This warehouse holds only the later retrieval, so the size of the revision is not measured here. `SolarPowerSelfConMWh` at `HourUTC` 2026-11-26 23:00 was 8.339997, matching the audit's local-midnight value of about 8.34 MWh. Three other night hours in the window were 11.253998, 7.668401, and 5.218786. Metadata `dataTo` observed the same day had moved to 2026-11-28T00:00:00 for settlement and 2026-12-08T23:45:00 for day-ahead prices. Column names and types had not changed.
- **Economic/technical rationale.** The loss columns are still far above the pre-18 November band of roughly 50–130 MWh, and the cause is unresolved. Replacing the flag with a silent acceptance would hide that. Replacing the stored 320–725 MWh values with the morning audit's 50,000 MWh values, or the reverse, would invent a series. The solar night values are large enough to flag and small enough that the cause remains the open estimation question in the audit.
- **Consequences.** The 48 settlement hours carry field-scoped loss flags. Generation and prices from the same hours stay usable. The original loss and solar numbers are unchanged. The open question of why the loss series broke, and whether a later publication replaces it, stays open. The 2020 classification boundary stays labelled as a sample boundary.
- **Status.** Accepted

## DEC-024

- **ID.** DEC-024
- **Date.** 7 December 2026
- **Decision.** Separate retrieval, pagination, temporal coverage, and analytical promotion. Skip a historical Elspot window only when every required UTC interval is already stored, or when the window requires none. Keep pages already retrieved when a later page fails. Reject incompatible resolution and unit metadata without converting it. Reject the wrong price area, non-finite numbers, misaligned intervals, contradictory timestamps, and duplicate analytical UTC keys. Return exit code 1 from `dk1 validate` and `dk1 rebuild` when a blocking error is present. Track derived-table freshness from the analytical source fingerprint. Write each raw batch once, and do not treat the parquet file and the DuckDB transaction as one atomic commit.
- **Evidence.** The independent review showed that one hourly Elspot row could mark a requested day complete, and that the previous test expected that skip. Live metadata on 7 December 2026 uses resolution `1 hour (PT1H)` or `15 minutes (PT15M)` and price unit `EUR per MWh`. The Energi Data Service sort guide uses comma-separated columns, ascending unless a column is followed by `desc`. `Forecasts_Hour` has several forecast types on one `HourUTC`. Settlement publication is described as 9–15 days. The day-ahead comment says a call between 13:00 and 14:00 CET is enough for the next delivery day.
- **Economic/technical rationale.** A day-ahead price and a physical volume are identified by the delivery instant. A missing first or last hour, a 23-hour spring day, or a 25-hour autumn day is a different information set from a day whose endpoints happen to be present. An unpublished settlement day is not an unexpected hole. A unit change from EUR/MWh to EUR/kWh would rescale every price if it were accepted quietly. A contradictory `TimeDK` must not become two prices for one UTC instant. A failed page must not discard the page that succeeded, and it also must not be described as a complete extract.
- **Consequences.** Required Elspot hours run from local 1999-07-01 through 2025-09-30 21:00 UTC. Settlement days within 15 local days of the as-of date, and future days, are expected unpublished. The next day-ahead day is unpublished before 14:00 Europe/Copenhagen. Forecast completeness is not assessed. Partial coverage promotes structurally valid rows and is not status `complete`. See DEC-025 for the exit code. `derived_lineage` is `missing`, `current`, or `stale`. `require_fresh_analytical` rejects anything except `current`. Raw `observations.parquet` is not replaced. Rebuild applies pending and promoted `complete` or `partial` snapshots and skips `failed`. The 15-day rule can hide a real hole inside the delay and can flag a publication that arrives on day 16. The 14:00 rule is the audited pickup description, not a gate-closure proof. An existing DuckDB file is not migrated by `CREATE TABLE IF NOT EXISTS`.

## DEC-025

- **ID.** DEC-025
- **Date.** 7 December 2026
- **Decision.** A response without a `records` array preserves pages already retrieved. Analytical identity uses a parsed timezone-aware UTC instant, so a trailing `Z` is not a second delivery hour. A finished retrieval that is missing required historical intervals returns exit code 5 and still promotes the valid rows with partial status. Publication delays and intervals outside the verified lifetime return exit code 0. Rebuild of a new DuckDB file reconstructs requested coverage windows from raw manifests and does not delete those snapshots. An older warehouse file is refused until it is moved aside.
- **Evidence.** A second page of valid JSON with no `records` array raised `ResponseShapeError` and dropped the first page. `2024-06-15T00:00:00` and `2024-06-15T00:00:00Z` were accepted as two keys. Partial coverage previously exited 0. A fresh warehouse had no `ingestion_runs` rows, so an entirely missing boundary day inside a partial snapshot was invisible.
- **Economic/technical rationale.** The first page is a real extract. Two spellings of one UTC instant are one price, not two. A missing required hour is a failed historical extract even when the rows that did arrive are worth keeping. The requested window is part of the provenance of that extract, and it has to survive replacement of the database file.
- **Consequences.** Exit code 5 means partial required coverage. Exit code 0 still covers validated coverage, expected unavailability, and forecast rows whose completeness is not assessed. `dk1 validate` remains exit code 1 for blocking errors. Rebuild writes mode `rebuild` rows from manifests with coverage `validated`, `partial`, or `expected_unavailable`. The safe procedure for a previous-schema `dk1.duckdb` is to move that file aside, leave `data/raw/` unchanged, and run `dk1 rebuild`.
- **Status.** Accepted

## DEC-026

- **ID.** DEC-026
- **Date.** 7 December 2026
- **Decision.** Phase 2A uses three ex-post residual-load definitions and does not propose a total domestic generation hierarchy. The preferred price comparison is domestic residual load. Settlement wind, and settlement wind plus the three solar size classes from the observed local 1 January 2020 boundary, are the only supported physical hierarchies. No forecasting model is selected.
- **Evidence.** The gross-consumption identity in section D of the source audit. On a constructed hour that closes, domestic residual load equals central + local + commercial + hydro + unknown production, including when `ExchangeGB_MWh` is null and omitted. A null Norway, Sweden, Germany or Great Belt exchange leaves that residual undefined. A null wind size class leaves all three residuals undefined. Negative solar self-consumption is retained. The 500 MWh bin width and the 150 EUR/MWh high-price reporting threshold were fixed before the historical sample was described. Reserved 2026 prices are excluded from distributional summaries by the sample-role function.
- **Economic/technical rationale.** Gross consumption already contains wind, solar, self-consumption and signed exchange. Subtracting wind and solar from it without removing exchange mixes trade into the horizontal axis of a price plot. Removing exchange produces an ex-post production residual, which is the right object to plot against price only if it is labelled as that residual and not as independent demand or as the Nord Pool stack. Hydro stays out of the renewable hierarchy because the overlap with local power is unresolved. Forcing a total-generation summing matrix would manufacture coherence.
- **Consequences.** Research code lives in `src/dk1_power/research/` and is exercised by deterministic tests. Charts are generated only from the local warehouse. `Forecasts_Hour` is not a pre-gate feature. A price-history and calendar benchmark remains the operational candidate that this warehouse can support. Point-in-time renewable and demand forecast vintages are still required before a genuine D-1 generation or price model can be estimated. The empirical closure of the identity on retrieved hours is reported in `docs/research/` and is not a claim for untested years.
- **Status.** Accepted

## DEC-027

- **ID.** DEC-027
- **Date.** 8 December 2026
- **Decision.** Descriptive Phase 2A research includes every DK1 observation from local 1 January 2020 through the latest stored delivery timestamp, including 2025 and 2026. The primary residual-demand measure is zone residual demand: grid consumption minus offshore wind, onshore wind and the solar size classes. Realised exchange is not subtracted from that measure. The previous domestic residual is retained as a domestic production residual. 2026 keeps the chronological role `examined` and is not described as an untouched holdout.
- **Evidence.** The user completed historical ingestion locally. The preliminary January–June 2020 price notes were a partial-download description. Commercial self-consumption ends at 2026-09-01 00:00 UTC in the Phase 1 quality rule, so a single grid-consumption series cannot be carried through that break without imputing a null. The published gross-consumption identity still implies that removing signed exchange from grid consumption recovers reported domestic generation when the same null addends are omitted.
- **Economic/technical rationale.** A residual used as a price covariate should leave trade inside the zone, because realised imports are an outcome of the same clearing. Subtracting them reproduces domestic generation and presents that generation as if it were residual demand. Grid consumption and gross consumption are different accounting boundaries. Splicing them at the self-consumption break would invent a continuous load series. Capture rates use one reference price on the same eligible hours as the generation weights. A rate is withheld when that reference is near zero or negative because division by a small or negative baseload price is not a value factor.
- **Consequences.** `price_distribution_permitted` includes `examined`. Zone residual demand is `rl_zone_mwh`. The gross-based residual is separate. Partial-year energy is not annualised. The eleven-node renewable hierarchy is the supported generation tree and is not total domestic generation. Forecast coherence stays at 1e-6 and source accounting stays at 0.001 MWh. No forecasting model is selected. DEC-026 remains the record of the earlier preference for the domestic residual on the partial sample. That preference is superseded for the descriptive price comparison.
- **Status.** Accepted

## DEC-028

- **ID.** DEC-028
- **Date.** 8 December 2026
- **Decision.** The provisional day-ahead research origin is 11:00 Europe/Copenhagen on D-1. Ordinary gate closure is stored as noon Europe/Copenhagen on that same civil day, including daylight saving. Both instants are stored in UTC. Historical DK1 auction prices enter the reconstructed track at 18:00 Europe/Copenhagen on D-1. That clock is not a verified publication timestamp. The verified track stays empty for these prices. 2025 and 2026 are retrospective evaluation windows, not untouched outcomes. No minimum training span of three years is imposed.
- **Evidence.** The user locked the origin and the local-noon gate after review of the Phase 2B architecture note. The warehouse stores hourly EUR prices and a retrieval time. It does not store the original auction publication time. Energinet's documented day-ahead pickup window is 13:00–14:00 CET, which is before 18:00 Europe/Copenhagen in both standard time and daylight time. Phase 2A already described 2025 and 2026, so those years cannot be an untouched holdout. Settlement has no vintage in this warehouse.
- **Economic/technical rationale.** A delivery timestamp is not the time a day-ahead price became known. Using the retrieval time would date every historical auction to the download. 18:00 local on D-1 is after gate closure in both seasons, so it does not admit the target day's auction at an 11:00 origin, and it does not pretend to be the exchange's timestamp. A fixed 24-hour UTC lag on the last hour of a 25-hour day lands on the target delivery date and is rejected. Training labels use the same reconstructed clock and are eligible only once that clock has passed. A short verified history, when one exists, is usable. Reconstructed settlement training, if used later, needs the separate D+16 08:30 Europe/Copenhagen embargo and a revision-risk disclosure. It is not promoted to the verified track.
- **Consequences.** `src/dk1_power/forecasting/` implements the origin, the as-of contract, price-history features, walk-forward P0/P1/P2 benchmarks, evaluation, and a physical forecast record that does not reconcile. Phase 2A formulas are unchanged. `sample_role` is unchanged. Benchmark scores from a fixture are marked as not DK1 findings. The command and limitations are in `docs/forecasting.md`.
- **Status.** Accepted

## DEC-029

- **ID.** DEC-029
- **Date.** 9 December 2026
- **Decision.** Historical day-ahead weather is the chunked NOAA GFS operational archive opened through dynamical.org, dataset `noaa-gfs-forecast`, for local delivery dates 2 May 2021 through 7 December 2026 inclusive. The primary cycle is 00:00 UTC on D-1 with leads 0–48. The only fallback is 12:00 UTC on D-2 with leads 0–60. The DK1 box is stored at native 0.25° resolution, 270 cells, with the ten catalog variables. Availability is reconstructed: 08:00 UTC for a 00:00 UTC cycle and 20:00 UTC for a 12:00 UTC cycle. The verified track stays empty. Archive `flushed_at` and the retrieval clock are recorded separately and are not publication times. Lead-zero radiation stays missing. The four incomplete November 2022 cycles named by the dynamical.org validation report stay readable and are not interpolated. No generation model is estimated.
- **Evidence.** The accepted December 2026 tile experiment. One DK1 point and the 15 by 18 box read the same spatial chunk, about 21 MB per 00:00 UTC run, against roughly 223 MB of global GRIB messages for one day of the same fields. Catalog attributes describe shortwave and average cloud as 1–6 hour means that reset every six forecast hours. Lead 0 of those fields was entirely missing on the extracted days. A 12 November 2024 object-storage timestamp near 03:44–03:50 UTC is earlier than 08:00 UTC and is not treated as a dissemination receipt. The validation report dated 15 August 2026 and rechecked 18 August 2026 names the four November 2022 initialisations. Autumn delivery from the D-2 12:00 UTC cycle ends at lead 59. The forecasting package already distinguishes verified, reconstructed and ex-post information, and it rejects a verified record without a publication timestamp.
- **Economic/technical rationale.** A day-ahead feature has to be a forecast that could have been in hand at 11:00 Europe/Copenhagen on D-1. Reanalysis and realised weather do not meet that test. Whole-file GRIB transfers are unnecessary once the geographic chunk can be selected before the arrays are loaded. Aggregating the 270 cells now would throw away the offshore, onshore and solar contrast the generation models still have to define. An 08:00 UTC reconstructed clock is inside the observed completion of the one inspected 00:00 UTC cycle and still before both seasonal origins, so it does not admit the cycle at the origin unless a recorded delay says otherwise. Calling the archive write time a publication time would date every historical run to the present download. Hourly radiation joined on the valid timestamp instead of the interval start would shift the solar covariate by one hour relative to settlement, which is labelled by the start of the hour. Negative rounding residue is a property of the stored floats, not a physical night-time flux to be clipped.
- **Consequences.** `src/dk1_power/weather_data/` plans, downloads, stores and queries regional snapshots under `data/weather/`. `docs/weather_acquisition.md` holds the Windows commands, the stop and resume procedure, and the full-history transfer estimate. Known delays are an explicit input. A missing run is a gap. Physical generation models, reconciliation and price models that use this weather are not part of this decision.
- **Status.** Accepted

## DEC-030

- **ID.** DEC-030
- **Date.** 9 December 2026
- **Decision.** The price-history benchmark adds a literature LEAR and a separate elastic net. P0, P1 and P2 stay on their Phase 2B definitions, including weekly refits, an expanding window, and P2's 2024 ridge grid. The LEAR estimator is scikit-learn `LassoLarsIC` with AIC, the same estimator class as the epftoolbox reference. The DK1 adaptation `dk1_dst_lear` keeps the four lag days and the 24 occurrence-1 hours, and it estimates 23-hour, 24-hour and 25-hour delivery days without filling a missing hour. The second autumn occurrence of local 02:00 is forecast from the occurrence-1 hour-2 equation plus the mean training-sample spread. The elastic net is not labelled a LEAR. Its L1 weight is one of 0.25, 0.5 and 0.75. Identity and asinh, and an expanding window against a pre-specified 728-day rolling window, are chosen on the 2024 hours every eligible candidate forecasts and then frozen. Diebold-Mariano tests use daily mean absolute errors. They are reported for 2025, 2026, and 2025–2026, and they are not used for selection.
- **Evidence.** Uniejewski, Nowotarski and Weron (2016) and Lago, Marcjasz, De Schutter and Weron (2021) specify one LASSO per hour on prices at lags 1, 2, 3 and 7, with weekday indicators and the penalty chosen by AIC on the LARS path, under a 24-hour day. Uniejewski, Weron and Ziel (2018) use the inverse hyperbolic sine, which remains defined for a negative price. Zou and Hastie (2005) define the elastic net for an L1 weight strictly between 0 and 1. Diebold and Mariano (1995), Newey and West (1987), and Harvey, Leybourne and Newbold (1997) are the references for the reported test. Danish delivery days have 23, 24 or 25 hours, and the autumn 02:00 hour occurs twice. The acquired weather archive and the neighbouring-price store are not read by this benchmark.
- **Economic/technical rationale.** A 24-hour LEAR design is not identified on a spring day that has no local hour 2, and it would merge the two autumn 02:00 hours. Leaving the missing hour missing avoids treating a non-existent hour as a zero price. The repeated hour has too few historical occurrences to support its own 96-coefficient LASSO, so the level comes from the occurrence-1 equation and only the mean spread is estimated from past pairs. asinh is estimated from training prices only, and standardisation is estimated from the rows inside each fit. Selecting the transform, the window and the elastic-net weight on the common 2024 hours, then freezing them, keeps 2025 and 2026 out of the specification search. A daily loss series is the object of the Diebold-Mariano test because hourly errors inside one delivery day are not independent. The seven-day lag is pre-specified. Lags 0, 14 and 28 are sensitivity columns.
- **Consequences.** The command is `python -m dk1_power.forecasting.strong_benchmark`. It does not alter `run_price_history_benchmark`. Exogenous columns can be registered later and are masked when their availability timestamp is after the origin. The day after a spring transition can have no LEAR forecast. Warehouse scores remain an ex-post chronological experiment under the reconstructed auction clock. Fixture scores are not DK1 findings.
- **Status.** Accepted

## DEC-031

- **ID.** DEC-031
- **Date.** 9 December 2026
- **Decision.** The restricted price-history design is compared with two ridge architectures that share predictors, training rows, the transform, one pooled centre and scale, the slope penalty, unpenalised intercepts, the frozen window, a daily refit, and the autumn-hour spread. `RIDGE-P` has one slope vector and a separate intercept for each occurrence-1 local hour. `RIDGE-H` has a separate slope vector and intercept for each of those hours. P2 remains the weekly baseline and keeps its own 2024 penalty rule. Hyperparameters are chosen by MAE on the 2024 hours every eligible candidate forecasts. Coverage is reported separately. Diebold-Mariano tests stay limited to 2025, 2026, and 2025–2026.
- **Evidence.** On one delivery day the 96 lag prices and the weekday indicators take the same values at every hour. A pooled equation with one intercept therefore issues the same forecast at every hour of that day. The published LEAR already estimates a separate equation per hour (Uniejewski, Nowotarski and Weron, 2016; Lago, Marcjasz, De Schutter and Weron, 2021). The Danish delivery day has 23, 24 or 25 hours.
- **Economic/technical rationale.** Hour-specific slopes are identified only when both architectures already have hour-specific intercepts. Putting the hour intercepts inside the penalty would shrink the daily shape and confound that comparison. The same unpenalised-intercept treatment is the one already used by P2. Scoring a candidate on the hours it alone chose to forecast would reward a model for skipping difficult hours. A shared gap is reported instead. A calendar-time Bartlett kernel keeps a missing day from being treated as the next observation. The primary p-value uses the Harvey, Leybourne and Newbold statistic and a Student-t reference on n−1 degrees of freedom. The unadjusted statistic is also reported against a standard normal reference. Sensitivity lags are not a selection rule.
- **Consequences.** The command and the `--smoke` check are in `docs/forecasting.md`. `coverage.json` records rows blocked only by a missing DST profile hour. The full run reads the local warehouse, prints flushed progress, and does not download data. Fixture and smoke scores are not DK1 findings. Weather and neighbouring prices remain outside this design.
- **Status.** Accepted

## Open items that are not yet decisions

The audit left the following unresolved. They are tracked in section G of `docs/data_source_audit.md`. They are not decisions, because the evidence does not yet support a rule.

- The MWh overlap between commercial self-consumption and solar self-consumption.
- The dates and MWh of hydro still inside `LocalPowerMWh`.
- The first non-null hour of `ExchangeGB_MWh`. The completed local warehouse places that hour in November 2023. The research tables report the timestamp they see. It is an availability boundary in the stored history, not a commissioning date, and it has not been matched to a system-operator notice here.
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
