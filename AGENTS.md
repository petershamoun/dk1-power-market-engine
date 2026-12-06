
# AGENTS.md
# DK1 Power Market Engine

## 1. Project Mission

Build a reproducible, research-grade analytical platform for
the Western Danish electricity market (DK1).

The project combines:

- Energinet electricity-market data.
- Physical generation and consumption accounting.
- Hierarchical time-series forecasting.
- Forecast reconciliation.
- Residual-load analysis.
- Probabilistic electricity-price forecasting.
- Empirical merit-order analysis.
- Structural market-shock simulation.
- An interactive trading-desk dashboard.

The intended audience includes energy economists, quantitative
analysts, electricity traders and economic consultants.

Economic validity, statistical rigour and reproducibility
always take priority over visual complexity.

## 2. Core Engineering Principles

These rules are mandatory:

1. Never invent API fields, units, observations or metadata.
2. Inspect official dataset metadata before implementing
   dataset-specific transformations.
3. Never silently replace missing values with zero.
4. Never silently interpolate missing electricity prices.
5. Never mix MW, MWh and EUR/MWh.
6. Never use realised delivery-day information in a
   day-ahead forecast.
7. Never include electricity prices in the physical
   generation summing matrix.
8. Never describe an empirical residual-load relationship
   as the actual Nord Pool submitted supply curve.
9. Never use random train/test splitting for time-series data.
10. Never commit large datasets, model binaries, database
    files, secrets or environment-specific files.
11. Never introduce infrastructure requiring an external
    database server.
12. Never claim a test passed unless it was executed.
13. Never merge a GitHub pull request without human approval.
14. Never modify unrelated functionality without justification.

## 3. Technology Stack

### Backend and research

- Python 3.11 or compatible newer version.
- pandas.
- NumPy.
- HTTPX.
- DuckDB.
- PyArrow / Parquet.
- StatsForecast.
- HierarchicalForecast.
- LightGBM.
- FastAPI.
- Pydantic.
- pytest.
- Ruff.

### Frontend

- React.
- TypeScript.
- Vite.
- Tailwind CSS.
- Recharts.
- Lucide icons.

Prefer established libraries over unnecessary custom
implementations.

Do not introduce dependencies without a clear reason.

## 4. Data Sources

Primary source:

https://api.energidataservice.dk

No API key is assumed to be necessary.

Candidate datasets:

- ProductionConsumptionSettlement
- Elspotprices
- DayAheadPrices
- Forecasts_Hour

Additional datasets may be considered when they materially
improve the economic analysis.

### Mandatory metadata inspection

Before implementing any dataset-specific transformation,
inspect its official metadata:

GET /meta/dataset/{datasetName}

Verify:

- Dataset description.
- Actual column names.
- Data types.
- Units.
- Timestamp conventions.
- Resolution.
- Update frequency.
- Historical coverage.
- Primary keys.
- Methodological changes.
- Known limitations.

Never assume that a column name from an earlier API
version remains valid.

### Historical price data

Elspotprices and DayAheadPrices must be investigated
as separate source datasets.

The historical hourly and newer 15-minute price data
must not be combined without an explicit documented
transformation.

Canonical modelling frequency: hourly.

Canonical price unit: EUR/MWh.

When aggregating 15-minute prices into hourly prices:

- Use UTC intervals.
- Require four valid quarter-hour observations.
- Calculate the arithmetic average.
- Flag incomplete hours.
- Preserve the original 15-minute observations.

Never silently interpolate missing prices.

Do not treat DKK and EUR price columns as separate
independent market observations.

### Settlement data

ProductionConsumptionSettlement contains realised
settlement observations, not automatically available
day-ahead forecast information.

Settlement data may be delayed and subsequently revised.

Document reporting delays, historical revisions and
methodological changes.

In particular, investigate the DataHub 3.0 methodology
transition and its effect on historical comparability.

Never assume that the latest settled observation was
available at the historical day-ahead forecast origin.

### Forecast datasets

Inspect Forecasts_Hour and other relevant official
forecast datasets before implementation.

Determine:

- Forecast issue timestamp.
- Delivery timestamp.
- Forecast horizon.
- Publication/update timing.
- Historical vintage availability.
- Whether the forecast was available before the
  chosen D-1 prediction cutoff.

A forecast intended for delivery-time operations is
not automatically suitable for a D-1 forecast.

Do not manufacture historical forecast vintages.

## 5. API Ingestion

Use HTTPX with:

- Explicit timeouts.
- HTTP status validation.
- JSON validation.
- HTTP 429 handling.
- Retry-After support.
- Bounded exponential backoff.
- Transient 5xx retry handling.
- Sequential pagination.
- Structured logging.

Respect the API's actual pagination response metadata.

Do not use unrestricted limit=0 for large historical
downloads.

Avoid downloading unchanged historical data repeatedly.

Support configurable date ranges and incremental updates.

Cache downloaded observations where appropriate.

Live API access must not be required for ordinary tests.

## 6. Time and DST Conventions

Canonical internal timestamp:

UTC, timezone-aware.

Market display timezone:

Europe/Copenhagen.

Use source UTC timestamps as the canonical temporal key
after verifying their meaning in the official metadata.

Local Danish timestamps must not be used as unique
database keys.

DST handling is mandatory:

- Spring transition: 23 local hourly intervals.
- Autumn transition: 25 local hourly intervals.
- Repeated local hours must remain distinguishable.
- UTC timestamps must remain unique.

Never deduplicate observations using naive local timestamps.

Never assume every Danish calendar day contains
exactly 24 hourly observations.

Convert timezones only at explicit boundaries.

## 7. Physical Market Accounting

Build the generation hierarchy using verified Energinet
metadata and historical category coverage.

The initial taxonomy should investigate:

- Offshore wind.
- Onshore wind.
- Solar PV.
- Central power.
- Local power.
- Commercial power.
- Hydro power.
- Unknown production.

These are candidate categories, not an assumption
that every category is available or comparable
throughout the entire historical sample.

Aggregate subcategories only where their definitions
support aggregation.

Avoid double-counting:

- Self-consumption.
- Grid-delivered generation.
- Solar production.
- Commercial generation.
- Overlapping historical classifications.

Maintain separate concepts for:

1. Domestic generation delivered to the grid.
2. Self-consumption.
3. Cross-border exchanges.
4. Gross consumption.
5. Grid losses.
6. Residual load.

Do not automatically interpret GrossConsumptionMWh
as an independent measurement of demand.

Do not assume the proposed five-category identity
represents complete domestic generation.

Document the exact accounting identity used.

Unexplained accounting residuals must be reported,
not artificially forced to zero.

## 8. Hierarchical Forecasting and Reconciliation

Use Nixtla StatsForecast for base physical-volume forecasts.

Use Nixtla HierarchicalForecast for reconciliation.

Compare appropriate methods, including:

- BottomUp.
- MinTrace.

Use suitable base forecasts and covariance estimation
for MinTrace.

The physical summing matrix must only contain
physical generation variables.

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

- Base forecast accuracy.
- Reconciled forecast accuracy.
- Coherence.
- Adjustment magnitude.
- Negative generation predictions.
- Performance by technology.

Never silently clip negative generation forecasts.

Any non-negativity adjustment must preserve coherence
and be tested separately.

## 9. Econometric and Forecasting Standards

Maintain two separate modelling tracks.

### Track A: Ex-post economic analysis

Use realised historical generation, consumption,
exchanges and prices to investigate historical
market relationships.

Clearly label this as ex-post analysis.

### Track B: Genuine day-ahead forecasting

Use only information available at the prediction origin.

For the initial operational forecasting convention,
use a configurable D-1 forecast origin before the
12:00 Europe/Copenhagen gate closure.

An 11:00 local cutoff may be used as the initial
conservative convention, subject to verification
against applicable market rules.

Every prediction must preserve:

- forecast_origin_at
- delivery_time_utc
- feature_available_at
- forecast_issued_at, when available
- source_dataset
- data_vintage

Mandatory availability rule:

    feature_available_at <= forecast_origin_at

Forbidden day-ahead predictors include:

- Realised delivery-day generation.
- Realised delivery-day consumption.
- Realised delivery-day interconnector flows.
- Realised delivery-day renewable production.
- Prices published after the forecast origin.
- Forecasts issued after the forecast origin.

Actual interconnector flows are endogenous market outcomes.

Do not use realised delivery-day flows as day-ahead
predictors.

Published interconnector capacity may be used if
its publication timestamp precedes the forecast origin.

If historical point-in-time forecast data is unavailable,
explicitly document the limitation.

Never present a revised-settlement backtest as a
genuine point-in-time operational backtest.

Use chronological expanding-window or rolling-window
validation.

Never use random cross-validation.

Do not tune on the final untouched test period.

## 10. Residual Load and Price Modelling

Basic residual-load definition:

    residual_load = load - wind - solar

Define the precise load measure before implementation.

Ensure all physical quantities use consistent
interval definitions and units.

Do not confuse MW capacity with MWh energy.

Residual load is an economic explanatory variable,
not a complete description of electricity-market
clearing.

The DK1 price also reflects:

- Cross-border capacity.
- Neighbouring bidding-zone conditions.
- Fuel prices.
- Carbon prices.
- Thermal availability.
- Hydro conditions.
- Congestion.
- Market coupling.

### LightGBM quantile modelling

Use separate quantile estimators:

- P10: alpha = 0.10.
- P50: alpha = 0.50.
- P90: alpha = 0.90.

Retain negative electricity prices.

Do not apply logarithmic transformations that cannot
accommodate negative prices.

Evaluate:

- MAE.
- RMSE.
- Pinball loss.
- P10-P90 empirical coverage.
- Prediction interval width.
- Quantile crossing.
- Negative-price performance.
- High-price/scarcity performance.

Compare against simple statistical and price-history
benchmarks.

Do not assume a complex model is superior because
its charts look convincing.

## 11. Empirical Merit-Order Analysis

The empirical relationship:

    price = f(residual_load, other_market_conditions)

must be described as a reduced-form empirical
merit-order proxy.

It is not the actual Nord Pool submitted supply curve.

Show conditional price distributions and the historical
support of residual load.

Make extrapolation outside the training support visible.

Do not impose economic monotonicity constraints
without testing and justifying them.

Explain the role of omitted market conditions.

## 12. Structural Shock Simulation

Required scenarios:

### Offshore wind shock

Reduce offshore wind supply by a configurable percentage.

### Load shock

Increase demand by a configurable percentage.

### Thermal outage

Represent an outage of Q MW as an equivalent
reduction in dispatchable supply:

    adjusted_residual_load = base_residual_load + Q

This is a reduced-form sensitivity assumption.

Do not claim plant-specific outage simulation without
verified unit-level availability data.

Do not invent installed capacity or outage schedules.

Recalculate scenario price distributions using
the appropriate backend model.

Clearly distinguish:

- Baseline scenario.
- Shocked scenario.
- Absolute price change.
- Percentage price change, when meaningful.

Flag extrapolation outside historical training support.

## 13. Local Infrastructure and Persistence

The entire application must work without external
database infrastructure.

Required local components:

- DuckDB.
- Parquet.
- Python.
- FastAPI.
- React.
- TypeScript.

Do not require:

- PostgreSQL server.
- Redis.
- Managed cloud database.
- Replit infrastructure.
- Paid hosting.
- External model-hosting service.

DuckDB is the local analytical warehouse.

Parquet is the raw and processed data format.

Avoid concurrent database writes from API requests.

Provide reproducible CLI commands for ingestion,
transformation and model training.

A fresh Cursor Cloud Agent VM must be able to
reproduce the project using committed source code,
configuration and documented commands.

Never rely on files left behind by a previous
cloud-agent session.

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

Do not reorganize an existing working repository
merely to match this structure.

## 15. Coding Standards

Python:

- Type hints.
- Small, testable functions.
- Clear separation of responsibilities.
- Pydantic schemas for API contracts.
- Explicit error handling.
- Structured logging.
- Ruff linting.
- pytest testing.

Frontend:

- TypeScript strict mode.
- Reusable components.
- Typed API responses.
- Explicit loading and error states.
- Separation of chart logic and API logic.

Avoid:

- Massive monolithic files.
- Duplicate implementations.
- Hardcoded production observations.
- Unexplained magic numbers.
- Silent exception handling.
- Unnecessary dependencies.
- Unnecessary abstractions.

## 16. Testing Requirements

Every implementation phase must include automated tests.

Python tests must run without external network access.

Use mocked HTTP responses and deterministic fixtures.

Required test areas include:

- API pagination.
- HTTP 429 handling.
- Metadata validation.
- Schema validation.
- Duplicate detection.
- DST transitions.
- UTC/local timezone conversion.
- Unit consistency.
- Missing-value handling.
- Physical accounting.
- Hierarchical coherence.
- Forecast information availability.
- Quantile ordering.
- Scenario calculations.
- FastAPI response contracts.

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

Do not claim a command passed unless it was
actually executed.

Optional live API tests must remain separate
from ordinary unit tests.

## 17. Git and Data Management

Never commit:

- Raw downloaded datasets.
- Large Parquet files.
- DuckDB database files.
- Trained model binaries.
- Virtual environments.
- node_modules.
- Build outputs.
- .env files.
- Credentials or secrets.

Commit:

- Source code.
- Tests.
- Small deterministic fixtures.
- Documentation.
- Configuration.
- Dependency lockfiles.

The .gitignore must protect generated data and
environment-specific files.

## 18. GitHub Pull Request Discipline

Implement the project in three sequential phases.

PR #1:
Data ingestion and local warehouse.

PR #2:
Physical forecasting, reconciliation, price modelling,
scenario simulation and FastAPI.

PR #3:
React trading-desk dashboard.

Each phase must use a separate branch and PR.

Do not combine phases into one PR.

Before completing any PR:

1. Inspect git status.
2. Review the complete diff.
3. Remove generated files.
4. Run relevant tests.
5. Run lint and build checks.
6. Run git diff --check.
7. Update relevant documentation.
8. Summarise implementation decisions.
9. Report incomplete work and limitations.

Do not modify unrelated files.

Do not merge PRs.

The repository owner reviews and merges each PR
before the next phase begins.

## 19. Documentation and Research Quality

Every important economic assumption must be documented.

Every important data transformation must be traceable.

Every model must document:

- Prediction target.
- Information set.
- Forecast origin.
- Training period.
- Validation methodology.
- Benchmark.
- Evaluation metrics.
- Known limitations.

The application should be understandable to an
economist or electricity trader who has not read
the source code.

Prioritise economic interpretation, transparency
and reproducibility over visual sophistication.
