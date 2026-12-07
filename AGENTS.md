# AGENTS.md

# DK1 Power Market Engine

## 1. Project Mission

Build a reproducible, research-grade analytical platform for the Western
Danish electricity market (DK1).

The project combines:

-   Energinet electricity-market data.
-   Physical generation and consumption accounting.
-   Hierarchical time-series forecasting.
-   Forecast reconciliation.
-   Residual-load analysis.
-   Probabilistic electricity-price forecasting.
-   Empirical merit-order analysis.
-   Structural market-shock simulation.
-   An interactive trading-desk dashboard.

The intended audience includes energy economists, quantitative analysts,
electricity traders and economic consultants.

Economic validity, statistical rigour and reproducibility always take
priority over visual complexity.

## 2. Core Engineering Principles

These rules are mandatory:

1.  Never invent API fields, units, observations or metadata.
2.  Inspect official dataset metadata before implementing
    dataset-specific transformations.
3.  Never silently replace missing values with zero.
4.  Never silently interpolate missing electricity prices.
5.  Never mix MW, MWh and EUR/MWh.
6.  Never use realised delivery-day information in a day-ahead forecast.
7.  Never include electricity prices in the physical generation summing
    matrix.
8.  Never describe an empirical residual-load relationship as the actual
    Nord Pool submitted supply curve.
9.  Never use random train/test splitting for time-series data.
10. Never commit large datasets, model binaries, database files, secrets
    or environment-specific files.
11. Never introduce infrastructure requiring an external database
    server.
12. Never claim a test passed unless it was executed.
13. Never merge a GitHub pull request without human approval.
14. Never modify unrelated functionality without justification.

## 3. Technology Stack

### Backend and research

-   Python 3.11 or compatible newer version.
-   pandas.
-   NumPy.
-   HTTPX.
-   DuckDB.
-   PyArrow / Parquet.
-   StatsForecast.
-   HierarchicalForecast.
-   LightGBM.
-   FastAPI.
-   Pydantic.
-   pytest.
-   Ruff.

### Frontend

-   React.
-   TypeScript.
-   Vite.
-   Tailwind CSS.
-   Recharts.
-   Lucide icons.

Prefer established libraries over unnecessary custom implementations.

Do not introduce dependencies without a clear reason.

## 4. Data Sources

Primary source:

https://api.energidataservice.dk

No API key is assumed to be necessary.

Candidate datasets:

-   ProductionConsumptionSettlement
-   Elspotprices
-   DayAheadPrices
-   Forecasts_Hour

Additional datasets may be considered when they materially improve the
economic analysis.

### Mandatory metadata inspection

Before implementing any dataset-specific transformation, inspect its
official metadata:

GET /meta/dataset/{datasetName}

Verify:

-   Dataset description.
-   Actual column names.
-   Data types.
-   Units.
-   Timestamp conventions.
-   Resolution.
-   Update frequency.
-   Historical coverage.
-   Primary keys.
-   Methodological changes.
-   Known limitations.

Never assume that a column name from an earlier API version remains
valid.

### Historical price data

Treat Elspotprices and DayAheadPrices as separate native source
datasets.

The initial source audit observed:

-   Elspotprices: hourly observations through 30 September 2025.
-   DayAheadPrices: 15-minute observations beginning 1 October 2025
    (Danish local time).

The observed transition has no overlapping delivery interval. The
initial observed boundary was the final Elspot hourly interval beginning
at 21:00 UTC on 30 September 2025, followed by the first DayAhead
quarter-hour interval beginning at 22:00 UTC. Revalidate these
boundaries against live metadata and records during ingestion.

Preserve source-native observations and resolution.

Canonical analytical comparison frequency: hourly. Canonical price unit:
EUR/MWh.

For 15-minute to hourly aggregation:

-   Group using UTC delivery intervals.
-   Require exactly four valid quarter-hour observations.
-   Calculate the arithmetic mean.
-   Flag incomplete hours.
-   Preserve all original quarter-hour observations.

The arithmetic mean represents the hourly time-average price, not a
volume-weighted transaction price.

Never interpolate missing prices.

Do not treat DKK and EUR price columns as independent market
observations. Retain the EUR series as canonical and use DKK values for
source validation where appropriate.

### Settlement data

ProductionConsumptionSettlement contains realised settlement
observations. These are not automatically available as information at a
historical day-ahead forecast origin.

The initial source audit found reporting delays and possible subsequent
revisions. Treat settlement values as ex-post observations unless
point-in-time availability and vintage history can be demonstrated.

Document the DataHub 3.0 transition and any other methodological or
classification breaks. Establish exact effective dates and affected
fields from official documentation and observed data; do not guess them.

Never assume the latest settled observation was available at the
historical day-ahead forecast origin.

### Forecast datasets

Inspect Forecasts_Hour and other relevant official forecast datasets
before implementation.

Determine:

-   Forecast issue timestamp and actual publication time.
-   Delivery timestamp.
-   Forecast horizon.
-   Forecast type and variable.
-   Publication/update timing.
-   Historical vintage availability.
-   Whether the forecast was available before the chosen D-1 prediction
    cutoff.

The initial source audit observed renewable forecast types including
offshore wind, onshore wind and solar. It also found that the
ForecastDayAhead values inspected were associated with publication
timing around 18:00 D-1. This is after the proposed 11:00 D-1 forecast
origin and after the day-ahead auction gate closure.

Treat this as an audit finding to revalidate against actual
issue/publication timestamps. A field named ForecastDayAhead is not
proof that the value was available before gate closure.

The initial catalog inspection did not identify a consumption forecast
in Forecasts_Hour. This does not prove that no alternative official or
external source exists.

Assess ForecastIntraday and ForecastCurrent separately. They must not be
used at a historical origin unless their actual publication time and
vintage are available.

Do not manufacture historical forecast vintages.

## 5. API Ingestion

Use HTTPX with:

-   Explicit timeouts.
-   HTTP status validation.
-   JSON validation.
-   HTTP 429 handling.
-   Retry-After support.
-   Bounded exponential backoff.
-   Transient 5xx retry handling.
-   Sequential pagination.
-   Structured logging.

Respect the API's actual pagination response metadata.

Do not use unrestricted limit=0 for large historical downloads.

Avoid downloading unchanged historical data repeatedly.

Support configurable date ranges and incremental updates.

Cache downloaded observations where appropriate.

Live API access must not be required for ordinary tests.

### Rate-limit discipline

Energinet API requests must be conservative.

-   Prefer sequential dataset requests.
-   Respect Retry-After when supplied.
-   Use bounded exponential backoff with a maximum attempt count and
    maximum elapsed retry time.
-   Avoid parallel historical downloads unless the API's documented
    limits and observed behaviour explicitly support them.
-   Do not repeatedly retry a rate-limited endpoint.
-   Record HTTP status codes, endpoint, dataset name, request parameters
    and retry attempts.
-   Distinguish rate limiting from missing, empty, unavailable or
    discontinued datasets.

A rate-limited response must never be interpreted as evidence that a
dataset does not exist or contains no data.

## 6. Time and DST Conventions

Canonical internal timestamp:

UTC, timezone-aware.

Market display timezone:

Europe/Copenhagen.

Use source UTC timestamps as the canonical temporal key after verifying
their meaning in the official metadata.

Local Danish timestamps must not be used as unique database keys.

DST handling is mandatory:

-   Spring transition: 23 local hourly intervals.
-   Autumn transition: 25 local hourly intervals.
-   Repeated local hours must remain distinguishable.
-   UTC timestamps must remain unique.

Never deduplicate observations using naive local timestamps.

Never assume every Danish calendar day contains exactly 24 hourly
observations.

Convert timezones only at explicit boundaries.

## 7. Physical Market Accounting

Physical accounting must be based on verified source definitions,
compatible units and mutually exclusive production categories.

The initial Energinet source audit identified the following candidate
categories and comparability issues:

-   Offshore wind: multiple size-class categories.
-   Onshore wind: multiple size-class categories.
-   Solar: historical classification changes.
-   Central power: separately identified production.
-   Local power: historical categories may include hydro.
-   Commercial power: separately classified in newer data.
-   Unknown production: retain separately where verified.
-   Self-consumption: an estimated component that must remain distinct
    from grid-delivered generation.

These categories are not automatically comparable, complete or additive
throughout the entire historical sample. Treat the audit findings as
hypotheses to revalidate against metadata, field definitions and
historical coverage.

### Generation hierarchy

Build the hierarchy only from verified, mutually exclusive
grid-delivered generation categories.

Potential aggregations include:

-   Offshore wind size classes into offshore wind, if definitions and
    coverage are compatible.
-   Onshore wind size classes into onshore wind, if definitions and
    coverage are compatible.
-   Solar categories into solar PV, only where their definitions and
    accounting boundaries are compatible.

Before aggregation, verify that source definitions, units, temporal
coverage and accounting boundaries support the operation.

Important historical considerations:

-   Solar classifications change historically.
-   Commercial power must not be assumed to be a separate category
    throughout the entire sample.
-   Local power may already contain historical hydro.
-   Hydro must not be added as an independent bottom-level node where it
    overlaps with local power.
-   Unknown production must remain separately identifiable where it is
    reported.
-   Self-consumption must not be mixed into grid-delivered generation
    without an explicit accounting definition.

Do not assume a complete historical partition exists.

If mutually exclusive categories cannot be established for a historical
period, restrict the hierarchy to a defensible sample, define a
documented alternative hierarchy, or report that reconciliation is not
valid for that period.

The top node must represent the sum of its verified bottom-level
physical generation categories. It must not include cross-border
exchanges, prices or unrelated accounting quantities.

### Separate physical and accounting concepts

Maintain separate variables for:

1.  Domestic generation delivered to the grid.
2.  Estimated self-consumption.
3.  Cross-border exchanges, with verified sign convention.
4.  GrossConsumptionMWh.
5.  Grid losses, where their definition and quality are verified.
6.  Independently defined or derived load measures.
7.  Residual load.

Do not double-count self-consumption, grid-delivered generation, solar
production, commercial generation, hydro or overlapping historical
classifications.

### Gross consumption and accounting identity

The initial source audit observed that GrossConsumptionMWh closely
matched the sum of reported production categories, including estimated
self-consumption, and signed cross-border exchanges in the inspected
observations.

Treat this as an observed accounting relationship, not as a universally
established identity for every historical period.

Before using the relationship historically:

-   Verify the exact production components.
-   Verify exchange sign conventions.
-   Check historical category coverage and definitions.
-   Check self-consumption treatment.
-   Check whether losses or other adjustments enter the relevant
    accounting boundary.
-   Quantify the accounting residual by period.
-   Test the identity across structural breaks.

GrossConsumptionMWh is a balance-derived accounting quantity in the
inspected observations. It must not automatically be described as an
independent measurement of electricity demand.

It may be retained as an ex-post gross-consumption or load proxy when
its construction and limitations are documented. Do not treat it as an
independent demand measurement alongside the components used to
construct it.

Do not assume the proposed five-category identity represents complete
domestic generation.

Unexplained accounting residuals must be reported, not artificially
forced to zero.

### Cross-border exchanges and losses

Keep cross-border exchanges separate from domestic generation.

Actual delivery-day interconnector flows are endogenous market outcomes
and must not be used as D-1 predictors.

Published capacity or availability information may be considered only
when its publication timestamp precedes the forecast origin.

Grid losses must be independently validated. The initial source audit
flagged implausible transmission/distribution loss observations
beginning around 18 November 2026. Recheck the live source and official
explanations before applying any exclusion.

Preserve original observations and attach quality flags. Do not silently
rescale, correct, clip or delete suspicious values. A loss-data anomaly
does not automatically invalidate unrelated production, consumption or
price fields.

## 8. Hierarchical Forecasting and Reconciliation

Use Nixtla StatsForecast for base physical-volume forecasts.

Use Nixtla HierarchicalForecast for reconciliation.

Compare appropriate methods, including:

-   BottomUp.
-   MinTrace.

Use suitable base forecasts and covariance estimation for MinTrace.

The physical summing matrix must only contain physical generation
variables.

Only construct a summing matrix after establishing that the bottom-level
series form a complete, mutually exclusive partition of the defined
top-level generation measure for the relevant sample. If that condition
does not hold, do not force reconciliation; document the scope
limitation or use a different verified hierarchy.

Electricity prices must NEVER enter this matrix.

For a simple hierarchy, mandatory coherence test:

    for timestamp in timestamps:
        assert abs(
            sum(bottom_level_forecasts[timestamp])
            - total_generation_forecast[timestamp]
        ) < 1e-6

For a general hierarchy, also verify:

    y_hat == S @ b_hat

within numerical tolerance for every timestamp.

Evaluate:

-   Base forecast accuracy.
-   Reconciled forecast accuracy.
-   Coherence.
-   Adjustment magnitude.
-   Negative generation predictions.
-   Performance by technology.

Never silently clip negative generation forecasts.

Any non-negativity adjustment must preserve coherence and be tested
separately.

## 9. Econometric and Forecasting Standards

Maintain two separate modelling tracks.

### Track A: Ex-post economic analysis

Use realised historical generation, consumption, exchanges and prices to
investigate historical market relationships.

Clearly label this as ex-post analysis.

Settlement observations may be delayed or revised. Unless historical
vintages and their availability times are available, do not describe an
ex-post analysis using the latest settled data as a point-in-time
backtest.

### Track B: Genuine day-ahead forecasting

Use only information available at the prediction origin.

For the initial operational forecasting convention, use a configurable
D-1 forecast origin before the 12:00 Europe/Copenhagen day-ahead gate
closure.

An 11:00 Europe/Copenhagen D-1 cutoff may be used as the initial
conservative convention. Verify the applicable market rules and
effective dates before treating it as a permanent market convention.

Every prediction must preserve:

-   forecast_origin_at
-   delivery_time_utc
-   feature_available_at
-   forecast_issued_at, when available
-   source_dataset
-   data_vintage, when available
-   retrieval_time_at, where relevant

Mandatory availability rule:

    feature_available_at <= forecast_origin_at

The timestamp must represent when the information could actually have
been known to the market participant, not merely the delivery timestamp
or the time at which the research database was downloaded.

Forbidden day-ahead predictors include:

-   Realised delivery-day generation.
-   Realised delivery-day consumption.
-   Realised delivery-day interconnector flows.
-   Realised delivery-day renewable production.
-   Prices published after the forecast origin.
-   Forecasts issued or published after the forecast origin.
-   Revised settlement observations whose historical availability at the
    origin cannot be demonstrated.

Actual interconnector flows are endogenous market outcomes. Do not use
realised delivery-day flows as day-ahead predictors.

Published interconnector capacity may be used if its publication
timestamp precedes the forecast origin and its historical vintage is
available.

### Known Energinet forecast limitations

The initial source audit observed renewable forecast types in
Forecasts_Hour, including offshore wind, onshore wind and solar.

The inspected ForecastDayAhead values were associated with publication
timing around 18:00 D-1. This is after the proposed 11:00 D-1 origin and
after the day-ahead auction gate closure.

Revalidate the actual issue/publication timestamps and historical
behaviour. The label ForecastDayAhead alone does not establish that a
value was available before gate closure.

The initial catalog inspection did not identify a consumption forecast
in Forecasts_Hour. This does not prove that no other official or
external source exists.

Assess ForecastIntraday and ForecastCurrent separately. Do not use
either at a historical origin unless its actual publication time and
point-in-time vintage are available.

Do not manufacture historical forecast vintages.

If Energinet does not provide suitable historical D-1 forecast vintages,
document the limitation and research additional sources, such as
archived weather forecasts or other verified market-data providers. Any
additional source must have issue timestamps and historical vintages
sufficient to reconstruct the D-1 information set.

If historical point-in-time forecast data is unavailable, explicitly
label the operational forecasting task as not yet supported by the
available data. Do not substitute realised delivery-day data and call it
a forecast.

Never present a revised-settlement backtest as a genuine point-in-time
operational backtest.

Use chronological expanding-window or rolling-window validation.

Never use random cross-validation.

Do not tune on the final untouched test period.

## 10. Residual Load and Price Modelling

Do not assume a single residual-load definition without first
establishing the underlying load measure and accounting boundaries.

Maintain separate variables for:

-   GrossConsumptionMWh.
-   Grid-delivered domestic generation.
-   Estimated self-consumption.
-   Cross-border exchanges.
-   Wind generation.
-   Solar generation.
-   Grid losses, where verified.
-   The selected load measure.
-   Residual load.

A basic residual-load relationship is:

    residual_load = load - wind - solar

This formula is only valid for the intended analytical purpose when the
load and renewable components use consistent accounting boundaries and
delivery intervals.

The initial source audit found that GrossConsumptionMWh is closely
related to reported production, estimated self-consumption and exchanges
in inspected observations. It must not automatically be treated as an
independent measurement of demand.

For ex-post analysis, a residual-load proxy may be constructed from a
documented load measure and consistent renewable production components.
Clearly label it as an ex-post proxy and explain its accounting
construction.

For genuine D-1 forecasting, use only load, wind and solar forecasts
that were issued and available by the forecast origin. Do not substitute
realised delivery-day values.

All components must use identical delivery intervals and consistent
units.

Do not confuse MW capacity with MWh energy:

-   MW represents average power or capacity.
-   MWh represents energy over a defined interval.
-   EUR/MWh represents an energy price.

If the model uses MW, convert all components to average power over the
same interval.

If the model uses MWh, all components must represent energy over the
same delivery interval.

Residual load is an economic explanatory variable, not a complete
description of electricity-market clearing.

The DK1 price also reflects:

-   Cross-border capacity.
-   Neighbouring bidding-zone conditions.
-   Fuel prices.
-   Carbon prices.
-   Thermal availability.
-   Hydro conditions.
-   Congestion.
-   Market coupling.

### LightGBM quantile modelling

Use separate quantile estimators:

-   P10: alpha = 0.10.
-   P50: alpha = 0.50.
-   P90: alpha = 0.90.

Retain negative electricity prices.

Do not apply logarithmic transformations that cannot accommodate
negative prices.

Evaluate:

-   MAE.
-   RMSE.
-   Pinball loss.
-   P10-P90 empirical coverage.
-   Prediction interval width.
-   Quantile crossing.
-   Negative-price performance.
-   High-price/scarcity performance.

Compare against simple statistical and price-history benchmarks.

Do not assume a complex model is superior because its charts look
convincing.

## 11. Empirical Merit-Order Analysis

The empirical relationship:

    price = f(residual_load, other_market_conditions)

must be described as a reduced-form empirical merit-order proxy.

It is not the actual Nord Pool submitted supply curve.

Show conditional price distributions and the historical support of
residual load.

Make extrapolation outside the training support visible.

Do not impose economic monotonicity constraints without testing and
justifying them.

Explain the role of omitted market conditions.

## 12. Structural Shock Simulation

Required scenarios:

### Offshore wind shock

Reduce offshore wind supply by a configurable percentage.

Calculate the shock using the baseline offshore wind quantity for the
same delivery interval. Define how missing, zero or negative baseline
values are handled. Do not silently substitute zero.

### Load shock

Increase the selected load measure by a configurable percentage.

Use the same load definition and accounting boundary as the baseline
residual-load calculation.

### Thermal outage

Represent an outage of Q MW as a reduction in dispatchable generation
capacity.

If residual load is expressed in MW:

    adjusted_residual_load_mw = base_residual_load_mw + Q_mw

If residual load is expressed as interval energy in MWh:

    adjusted_residual_load_mwh = (
        base_residual_load_mwh
        + Q_mw * interval_duration_hours
    )

For example, a 100 MW outage corresponds to:

-   100 MWh over a one-hour interval.
-   25 MWh over a 15-minute interval.

This is a reduced-form sensitivity assumption. It is not a
unit-commitment or plant-level dispatch model.

Do not claim plant-specific outage simulation without verified
unit-level availability, capacity and operating constraints.

Do not invent installed capacity or outage schedules.

Recalculate scenario price distributions using the appropriate backend
model.

Clearly distinguish:

-   Baseline scenario.
-   Shocked scenario.
-   Absolute price change.
-   Percentage price change, when meaningful.
-   Whether the scenario is inside historical feature support or
    requires extrapolation.

Flag extrapolation outside historical training support. Do not describe
reduced-form scenario outputs as causal estimates of actual
market-clearing outcomes.

## 13. Local Infrastructure and Persistence

The entire application must work without external database
infrastructure.

Required local components:

-   DuckDB.
-   Parquet.
-   Python.
-   FastAPI.
-   React.
-   TypeScript.

Do not require:

-   PostgreSQL server.
-   Redis.
-   Managed cloud database.
-   Replit infrastructure.
-   Paid hosting.
-   External model-hosting service.

DuckDB is the local analytical warehouse.

Parquet is the raw and processed data format.

Avoid concurrent database writes from API requests.

Provide reproducible CLI commands for ingestion, transformation and
model training.

A fresh Cursor Cloud Agent VM must be able to reproduce the project
using committed source code, configuration and documented commands.

Never rely on files left behind by a previous cloud-agent session.

## 14. Repository Structure

Use the following target structure where appropriate:

    dk1-power-market-engine/
    |
    |-- AGENTS.md
    |-- README.md
    |-- Makefile
    |-- pyproject.toml
    |-- .gitignore
    |
    |-- src/
    |   |-- dk1_power/
    |       |-- data/
    |       |-- domain/
    |       |-- reconciliation/
    |       |-- forecasting/
    |       |-- simulation/
    |       |-- api/
    |
    |-- frontend/
    |   |-- src/
    |       |-- components/
    |       |-- features/
    |       |-- hooks/
    |       |-- lib/
    |       |-- types/
    |
    |-- tests/
    |   |-- fixtures/
    |   |-- unit/
    |   |-- integration/
    |
    |-- data/
    |   |-- raw/
    |   |-- processed/
    |   |-- warehouse/
    |
    |-- docs/
        |-- architecture.md
        |-- data_dictionary.md
        |-- data_source_audit.md
        |-- methodology.md
        |-- model_card.md
        |-- decision_log.md

Do not reorganize an existing working repository merely to match this
structure.

## 15. Coding Standards

Python:

-   Type hints.
-   Small, testable functions.
-   Clear separation of responsibilities.
-   Pydantic schemas for API contracts.
-   Explicit error handling.
-   Structured logging.
-   Ruff linting.
-   pytest testing.

Frontend:

-   TypeScript strict mode.
-   Reusable components.
-   Typed API responses.
-   Explicit loading and error states.
-   Separation of chart logic and API logic.

Avoid:

-   Massive monolithic files.
-   Duplicate implementations.
-   Hardcoded production observations.
-   Unexplained magic numbers.
-   Silent exception handling.
-   Unnecessary dependencies.
-   Unnecessary abstractions.

## 16. Testing Requirements

Every implementation phase must include automated tests.

Python tests must run without external network access.

Use mocked HTTP responses and deterministic fixtures.

Required test areas include:

-   API pagination.
-   HTTP 429 handling.
-   Metadata validation.
-   Schema validation.
-   Duplicate detection.
-   DST transitions.
-   UTC/local timezone conversion.
-   Unit consistency.
-   Missing-value handling.
-   Physical accounting.
-   Hierarchical coherence.
-   Forecast information availability.
-   Quantile ordering.
-   Scenario calculations.
-   FastAPI response contracts.

Mandatory commands:

    pytest -q
    ruff check .
    git diff --check

If mypy is configured:

    mypy src/

Frontend phases must additionally run:

    npm ci
    npm run lint
    npm run test
    npm run build

Do not claim a command passed unless it was actually executed.

Optional live API tests must remain separate from ordinary unit tests.

## 17. Git and Data Management

Never commit:

-   Raw downloaded datasets.
-   Large Parquet files.
-   DuckDB database files.
-   Trained model binaries.
-   Virtual environments.
-   node_modules.
-   Build outputs.
-   .env files.
-   Credentials or secrets.

Commit:

-   Source code.
-   Tests.
-   Small deterministic fixtures.
-   Documentation.
-   Configuration.
-   Dependency lockfiles.

The .gitignore must protect generated data and environment-specific
files.

## 18. GitHub and Change-Control Discipline

Implement the project in three sequential phases.

PR #1: Data ingestion and local warehouse.

PR #2: Physical forecasting, reconciliation, price modelling, scenario
simulation and FastAPI.

PR #3: React trading-desk dashboard.

Each phase must be developed and reviewed separately. Do not combine
phases into one change set.

### Human ownership of repository changes

The repository owner controls all commits and merges.

AI agents must not:

-   Commit changes.
-   Push directly to main.
-   Merge pull requests.
-   Change repository settings or branch protections.
-   Modify unrelated files without explicit approval.

Agents may inspect the repository, propose changes, and prepare an
isolated working-tree diff for review. The repository owner must inspect
and approve the complete diff and perform the commit and merge actions.

If a particular Cloud Agent workflow requires an agent-authored commit
or push to transfer its changes, stop and explain that requirement
before proceeding. Do not bypass this rule.

### Required review before a phase is considered complete

1.  Inspect git status.
2.  Review the complete diff.
3.  Remove generated files.
4.  Run relevant tests.
5.  Run lint and build checks.
6.  Run git diff --check.
7.  Update relevant documentation.
8.  Summarise implementation decisions.
9.  Report incomplete work and limitations.

Do not claim a command passed unless it was executed.

Do not merge changes automatically.

The repository owner reviews, commits and merges each phase before the
next phase begins.

## 19. Documentation and Research Quality

Every important economic assumption must be documented.

Every important data transformation must be traceable.

Every model must document:

-   Prediction target.
-   Information set.
-   Forecast origin.
-   Training period.
-   Validation methodology.
-   Benchmark.
-   Evaluation metrics.
-   Known limitations.

The application should be understandable to an economist or electricity
trader who has not read the source code.

Prioritise economic interpretation, transparency and reproducibility
over visual sophistication.

## 20. Energinet Source Audit Governance

Maintain a dated source audit in:

    docs/data_source_audit.md

Maintain verified field definitions and units in:

    docs/data_dictionary.md

Maintain material accounting and modelling decisions in:

    docs/decision_log.md

The source audit must distinguish:

-   Verified metadata.
-   Actual API observations.
-   Economic interpretation.
-   Unresolved assumptions.
-   Known data-quality problems.

Record the dataset name, endpoint, retrieval date, query parameters,
source timestamp fields and relevant response metadata for
reproducibility.

Document source-specific anomalies with their observed dates, affected
fields, evidence and potential impact.

Known anomalies must be rechecked against the live source and official
explanations before being treated as permanently invalid.

Do not hardcode temporary data-quality exclusions without documenting
their justification, effective period and review criteria.

AGENTS.md defines enduring engineering and governance rules. The source
audit documents the current state of external data and must be updated
when new evidence changes the understanding of the source.
