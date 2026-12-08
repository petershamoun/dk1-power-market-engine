# Phase 2A research

Descriptive research uses every DK1 observation from local 1 January 2020 through the latest timestamp in the warehouse. That includes 2025 and 2026. `sample_role` still marks 2020–2024 as `development`, 2025 as `validation` and 2026 as `examined`. The examined label means those outcomes have been described. They are not an untouched model-selection holdout.

No forecasting model is fit. Settlement volumes are ex-post accounting quantities. Prices do not enter a physical sum.

Run the package from the repository root after `dk1 transform`:

```text
uv run --locked python research/run_all.py
```

Tables and figures are written to `research/outputs/`, which is gitignored. Captions and sample counts are taken from that run. This note does not repeat counts from an earlier partial download.

## Chapters

1. [Measurement and physical accounting](01_measurement.md)
2. [Structural transformation](02_structure.md)
3. [Residual demand and price formation](03_residual_demand.md)
4. [Renewable market value](04_renewable_value.md)
5. [Market coupling](05_market_coupling.md)
6. [Prices and extreme regimes](06_prices.md)
7. [Forecastability and hierarchy](07_forecastability.md)

The machine-readable layout is [output_schema.md](output_schema.md). A later service can read `research/outputs/schema.json` and the CSV files. It should not reimplement the formulas.
