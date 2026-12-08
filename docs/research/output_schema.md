# Research output schema

`research/outputs/schema.json` repeats this layout with `schema_version` `phase2a-review-1`. Energy columns are MWh. A blank numeric cell is a null, not a zero.

Hourly prices are complete derived EUR/MWh hours. From 1 October 2025 a complete hour is the arithmetic mean of four native quarter-hours, not a volume-weighted price. `06_quarter_hour_spans.csv` keeps the native quarter-hour range inside each UTC hour. It is not a substitute for the hourly series.

`02_annual_energy.csv` has `complete_component_year` and no `annualised` column. Partial-year sums are not scaled. `02_ytd_energy.csv` and `02_rolling_12m.csv` set `annualised` to false. Year-to-date rows also carry `missing_hours`, `coverage` and `complete_window` for gaps inside the common window.

`generated_at_utc` in `manifest.json` is timezone-aware UTC.

| File | Grain | Columns a later service should treat as stable |
| --- | --- | --- |
| `manifest.json` | one successful run | `generated_at_utc`, `catalog.physical_hours`, `catalog.price_hours`, `catalog.matched_hours`, `catalog.latest_settlement_local` |
| `tables/01_sample_catalog.json` | one run | the same catalog, including `coverage_by_year` |
| `tables/01_coverage_by_year.csv` | local year | `observed_hours`, `expected_hours`, `missing_hours`, `coverage`, `calendar_label`, `annualised` |
| `tables/01_missing_intervals.csv` | missing hour | `hour_utc`, `local_timestamp`, `location`, `interpretation`, `warehouse_expectation` |
| `tables/01_field_availability.csv` | one row per column | `observed_hours`, `null_hours`, `first_observed_utc`, `last_observed_utc` |
| `tables/01_null_rates.csv` | role, year and column | null counts |
| `tables/01_accounting_status.csv` | role, year and status | hours |
| `tables/01_quality_counts.csv` | issue | `severity`, `issue_type`, `affected_fields`, `count` |
| `tables/01_quality_details.csv` | issue | `issue_type`, `delivery_utc`, `expectation` |
| `tables/01_hierarchy_eligibility.csv` | node or proposal | `name`, `level`, `parent`, `supported_as_total_generation` |
| `tables/01_self_consumption_break.json` | one run | counts before and after 2026-09-01 UTC |
| `tables/01_identity_tolerances.json` | one run | source tolerance 0.001 MWh and forecast tolerance 1e-6 |
| `tables/02_annual_energy.csv` | year and column | `energy_mwh`, `energy_gwh`, `observed_hours`, `null_hours`, `complete_component_year` |
| `tables/02_ytd_energy.csv` | year and column | `cutoff_month_day`, `energy_mwh`, `window_hours`, `expected_hours`, `missing_hours`, `coverage`, `complete_window`, `annualised` |
| `tables/02_monthly_means.csv` | role, column and month | `mean_mwh`, `hours` |
| `tables/02_diurnal_means.csv` | role, column and clock hour | `sample_role`, `local_hour`, `mean_mwh`, `hours` |
| `tables/02_rolling_12m.csv` | window end and column | `energy_mwh`, `expected_hours`, `coverage`, `complete_window`, `annualised` |
| `tables/02_six_category_composition.csv` | local year | `mean_hourly_share_*`, `energy_share_*`. Annual composition uses `energy_share`. Not total domestic generation |
| `tables/03_zone_price_bins.csv` | 500 MWh bin | `n`, `p10`, `p50`, `p90`, `share_negative`, `share_high`, `report_quantiles` |
| `tables/03_zone_price_by_year.csv` | local year and 500 MWh bin | the same bin columns and the 100-hour safeguard |
| `tables/03_zone_price_by_season.csv` | season and bin | the same bin columns |
| `tables/03_zone_price_by_hour.csv` | clock hour and bin | the same bin columns |
| `tables/03_residual_notes.json` | one run | zone formula, `matched_hours` |
| `tables/04_capture_sample.csv` | technology | `eligible_hours`, `capture_price_eur_mwh`, `reference_price_eur_mwh`, `capture_spread_eur_mwh`, `capture_rate`, `excluded_negative_mwh` |
| `tables/04_capture_by_year.csv` | technology and year | the capture columns |
| `tables/04_capture_by_month.csv` | technology, year and month | the capture columns |
| `tables/04_capture_by_hour.csv` | technology and clock hour | the capture columns |
| `tables/05_exchange_availability.csv` | interconnector | `observed_hours`, `null_hours`, `first_observed_utc` |
| `tables/05_exchange_by_series.csv` | year and interconnector | `import_share`, `export_share`, `exact_zero_share`, `null_hours` |
| `tables/05_exchange_by_zone_bin.csv` | zone-residual bin | exchange on observed hours |
| `tables/05_coupling_notes.json` | one run | import sign and availability boundary |
| `tables/06_price_by_year.csv` | local year | hourly `n`, `mean`, `median`, `share_negative`, `share_zero`, `share_high` |
| `tables/06_price_by_month.csv` | local year and month | hourly price distribution |
| `tables/06_price_by_hour.csv` | clock hour | hourly price distribution |
| `tables/06_price_by_weekday.csv` | weekday | hourly price distribution |
| `tables/06_episodes.json` | one run | negative hourly episodes on exact consecutive UTC hours |
| `tables/06_price_duration.csv` | hourly price | duration curve of complete hourly EUR prices |
| `tables/06_quarter_hour_spans.csv` | UTC hour | `complete`, `mean_eur_mwh`, `minimum_eur_mwh`, `maximum_eur_mwh`, `range_eur_mwh` |
| `tables/06_quarter_hour_summary.json` | one run | native quarter-hour shape, separate from hourly averages |
| `tables/07_autocorrelation.csv` | sample role, series and lag | `sample_role`, `lag_hours`, `n_pairs`, `correlation` |
| `tables/07_deseasonalised_autocorrelation.csv` | lag | offshore autocorrelation after calendar means are removed |
| `tables/07_cross_dependence.csv` | role and pair | pairwise correlations |
| `tables/07_dispersion_by_year.csv` | year and column | `n`, `std_mwh`, `p10`, `p50`, `p90` |
| `tables/07_hierarchy_and_benchmarks.json` | one run | `nodes`, `coherence_tolerance`, `benchmarks` |

`rl_zone_mwh` is zone residual demand. `rl_domestic_mwh` is the domestic production residual. `rl_gross_based_mwh` is the gross-based residual. There is no `04_capture.csv`. Figures under `figures/` are drawings of these tables. Light files have no suffix. Dark twins use `_dark` before the extension. A manifest is written only when the full seven-chapter run finishes.
