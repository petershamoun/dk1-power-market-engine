"""Seven ex-post research chapters.

Calculations live in the research modules. This module writes tables, figures
and a schema the later application can read. It does not fit a forecasting model
and it does not download data.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from dk1_power.config import DEFAULT_ACCOUNTING_TOLERANCE_MWH
from dk1_power.data.errors import StaleAnalyticalDataError
from dk1_power.data.quality import COMMERCIAL_SELF_CONSUMPTION_END_UTC
from dk1_power.research.capture import capture_frame
from dk1_power.research.definitions import (
    DESCRIPTIVE_ROLES,
    FORECAST_COHERENCE_TOLERANCE,
    RENEWABLE_COLUMNS,
    hierarchy_proposals,
    renewable_hierarchy_nodes,
)
from dk1_power.research.load import ResearchExtract, load_extract
from dk1_power.research.plotting import (
    annual_generation,
    autocorrelation_bars,
    capture_spreads,
    coverage_bars,
    diurnal_profiles,
    price_duration,
    quantile_curves,
    residual_hexbin,
    ytd_generation,
)
from dk1_power.research.samples import (
    figure_caption,
    fill_year_span,
    in_common_ytd,
    latest_complete_local_day,
    missing_delivery_hours,
    year_coverage,
)
from dk1_power.research.statistics import (
    binned_conditional_prices,
    negative_price_episodes,
    price_duration_curve,
    price_shape,
    remove_calendar_means,
    within_hour_quarter_spans,
)
from dk1_power.research.statistics import (
    correlation_at_exact_lags as lag_correlation,
)
from dk1_power.research.studies import (
    ENERGY_COLUMNS,
    EXCHANGE_COLUMNS,
    PHYSICAL_LAGS,
    accounting_status_counts,
    annual_component_energy,
    calendar_mean,
    cross_dependence,
    descriptive_panel,
    domestic_identity_check,
    exchange_availability,
    exchange_by_residual_bin,
    exchange_series_by_year,
    field_availability,
    negative_episode_table,
    null_rates,
    price_by_clock,
    rolling_twelve_month_energy,
    series_dependence,
    six_category_composition,
    variance_by_year,
    year_to_date_energy,
)

OUTPUT_DIR = Path("research/outputs")
DETAIL_ISSUE_TYPES = {
    "missing_delivery_interval",
    "suspicious_physical_value",
    "suspicious_loss",
    "accounting_discrepancy",
    "known_classification_break",
}

SETTLEMENT_SOURCE = "Energinet settlement, DK1"
PRICE_SOURCE = "Energinet day-ahead prices, DK1"
MATCHED_SOURCE = "Energinet settlement and day-ahead prices, DK1"

OUTPUT_SCHEMA: dict[str, Any] = {
    "schema_version": "phase2a-review-1",
    "units": {
        "energy": "MWh",
        "price_hourly": (
            "EUR/MWh. A complete derived hour. From 1 October 2025 the hour is the arithmetic mean "
            "of four native quarter-hours, not a volume-weighted price."
        ),
        "price_quarter_hour": (
            "EUR/MWh. Native DayAheadPrices quarter-hours in 06_quarter_hour_spans.csv. "
            "Not interchangeable with the hourly series."
        ),
        "capture_rate": "1",
    },
    "primary_residual": "rl_zone_mwh",
    "domestic_production_residual": "rl_domestic_mwh",
    "gross_based_residual": "rl_gross_based_mwh",
    "notes": [
        "Nulls are omitted. They are not zeros.",
        "02_annual_energy.csv has complete_component_year and no annualised column. Partial-year sums are not scaled.",
        "02_ytd_energy.csv and 02_rolling_12m.csv set annualised to false and keep coverage and missing-hour flags.",
        "Zone residual demand does not subtract realised exchange.",
        "The domestic series is a production residual when the published identity closes.",
        "Hourly capture prices after 1 October 2025 are hourly market-value proxies.",
        "Six-category energy_share is the annual composition. mean_hourly_share is the mean of hourly shares.",
        "Neither six-category share is total domestic generation.",
        "2026 rows are descriptive. sample_role examined means those outcomes are not an untouched holdout.",
        "Forecast coherence tolerance is 1e-6. Source accounting tolerance is separate.",
        "generated_at_utc is timezone-aware UTC.",
    ],
    "tables": {
        "01_sample_catalog.json": "physical, price and matched counts, coverage and latest timestamps.",
        "01_coverage_by_year.csv": (
            "local_year, observed_hours, expected_hours, missing_hours, coverage, calendar_label, annualised."
        ),
        "01_missing_intervals.csv": "hour_utc, local_timestamp, location, interpretation, warehouse_expectation.",
        "01_field_availability.csv": (
            "one row per column: observed_hours, null_hours, first_observed_utc, last_observed_utc."
        ),
        "01_null_rates.csv": "null counts by sample role, local year and column.",
        "01_accounting_status.csv": "hours by sample role, local year and accounting status.",
        "01_quality_counts.csv": "severity, issue_type, affected_fields, count.",
        "01_quality_details.csv": "issue_type, severity, expectation, affected_fields, delivery_utc.",
        "01_hierarchy_eligibility.csv": "name, level, parent, supported_as_total_generation.",
        "01_self_consumption_break.json": "commercial self-consumption counts before and after 2026-09-01 UTC.",
        "01_identity_tolerances.json": "source accounting tolerance 0.001 MWh and forecast coherence tolerance 1e-6.",
        "02_annual_energy.csv": (
            "local_year, column, energy_mwh, energy_gwh, observed_hours, null_hours, complete_component_year."
        ),
        "02_ytd_energy.csv": (
            "cutoff_month_day, energy_mwh, window_hours, expected_hours, missing_hours, "
            "coverage, complete_window, annualised."
        ),
        "02_monthly_means.csv": "sample_role, column, local_month, mean_mwh, hours.",
        "02_diurnal_means.csv": "sample_role, column, local_hour, mean_mwh, hours.",
        "02_rolling_12m.csv": "energy_mwh, observed_hours, expected_hours, coverage, complete_window, annualised.",
        "02_six_category_composition.csv": (
            "mean_hourly_share_* and energy_share_* for the six categories. energy_share is the annual composition."
        ),
        "03_zone_price_bins.csv": (
            "500 MWh bin_left_mwh, n, p10, p50, p90, share_negative, share_high, report_quantiles."
        ),
        "03_zone_price_by_year.csv": "local_year plus the same 500 MWh bins and the 100-hour quantile safeguard.",
        "03_zone_price_by_season.csv": "season plus the same bin columns.",
        "03_zone_price_by_hour.csv": "local_hour plus the same bin columns.",
        "03_residual_notes.json": "zone formula, matched_hours, and the statement that the curve is not a bid stack.",
        "04_capture_sample.csv": (
            "technology, eligible_hours, capture_price_eur_mwh, reference_price_eur_mwh, "
            "capture_spread_eur_mwh, capture_rate."
        ),
        "04_capture_by_year.csv": "technology, local_year, and the capture columns.",
        "04_capture_by_month.csv": "technology, local_year, local_month, and the capture columns.",
        "04_capture_by_hour.csv": "technology, local_hour, and the capture columns.",
        "05_exchange_availability.csv": "interconnector, observed_hours, null_hours, first_observed_utc.",
        "05_exchange_by_series.csv": "one interconnector at a time. Null hours are not zeros.",
        "05_exchange_by_zone_bin.csv": "exchange by 500 MWh zone-residual bin.",
        "05_coupling_notes.json": "import sign, availability boundary, no utilisation rate.",
        "06_price_by_year.csv": (
            "hourly EUR price distribution by local year: n, mean, median, share_negative, share_zero, share_high."
        ),
        "06_price_by_month.csv": "hourly EUR price distribution by local year and month.",
        "06_price_by_hour.csv": "hourly EUR price distribution by local clock hour.",
        "06_price_by_weekday.csv": "hourly EUR price distribution by local weekday.",
        "06_episodes.json": "negative hourly price episodes on exact consecutive UTC hours.",
        "06_price_duration.csv": "hourly price duration curve.",
        "06_quarter_hour_spans.csv": (
            "native quarter-hour complete, mean_eur_mwh, minimum_eur_mwh, maximum_eur_mwh, range_eur_mwh."
        ),
        "06_quarter_hour_summary.json": "native quarter-hour price shape, kept separate from hourly averages.",
        "07_autocorrelation.csv": "sample_role, column, lag_hours, n_pairs, correlation.",
        "07_deseasonalised_autocorrelation.csv": "offshore autocorrelation after removing calendar means.",
        "07_cross_dependence.csv": "pairwise correlations among offshore, onshore and solar.",
        "07_dispersion_by_year.csv": "local_year, column, n, std_mwh, p10, p50, p90.",
        "07_hierarchy_and_benchmarks.json": (
            "eleven-node renewable hierarchy, coherence tolerance, and day-ahead benchmark limits."
        ),
    },
}


def run_all() -> int:
    """Run all seven chapters against the local warehouse.

    The manifest is written only after every chapter has finished. A failure
    removes any manifest so an earlier successful run is not left in place.
    """

    extract, output, code = _open(clear_outputs=True)
    if extract is None or output is None:
        return code
    try:
        catalog = _catalog(extract)
        _write_json(catalog, output / "tables" / "01_sample_catalog.json")
        _write_chapters(extract, output, catalog)
        _write_json(OUTPUT_SCHEMA, output / "schema.json")
        _write_manifest(extract, output, catalog)
        _print_catalog(catalog)
    except Exception:
        manifest = output / "manifest.json"
        if manifest.is_file():
            manifest.unlink()
        raise
    return 0


def run_chapter(number: int) -> int:
    """Run one chapter. Numbers are 1 through 7.

    Other chapters' files are left in place.
    """

    runners = {
        1: chapter_measurement,
        2: chapter_structure,
        3: chapter_residual,
        4: chapter_capture,
        5: chapter_coupling,
        6: chapter_prices,
        7: chapter_forecastability,
    }
    if number not in runners:
        raise ValueError("chapter must be 1 through 7")
    extract, output, code = _open(clear_outputs=False)
    if extract is None or output is None:
        return code
    catalog = _catalog(extract)
    _write_json(catalog, output / "tables" / "01_sample_catalog.json")
    runners[number](extract, output, catalog)
    _write_json(OUTPUT_SCHEMA, output / "schema.json")
    return 0


def _write_chapters(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    chapter_measurement(extract, output, catalog)
    chapter_structure(extract, output, catalog)
    chapter_residual(extract, output, catalog)
    chapter_capture(extract, output, catalog)
    chapter_coupling(extract, output, catalog)
    chapter_prices(extract, output, catalog)
    chapter_forecastability(extract, output, catalog)


def chapter_measurement(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    coverage = _descriptive_coverage(panel)
    _write(coverage, output / "tables" / "01_coverage_by_year.csv")
    missing = _missing_settlement(extract)
    _write(missing, output / "tables" / "01_missing_intervals.csv")
    fields = field_availability(
        panel,
        ENERGY_COLUMNS
        + EXCHANGE_COLUMNS
        + (
            "grid_consumption_mwh",
            "grid_loss_transmission_mwh",
            "grid_loss_distribution_mwh",
        ),
    )
    _write(fields, output / "tables" / "01_field_availability.csv")
    _write(null_rates(panel, ENERGY_COLUMNS + EXCHANGE_COLUMNS), output / "tables" / "01_null_rates.csv")
    _write(accounting_status_counts(panel), output / "tables" / "01_accounting_status.csv")
    _write(_issue_counts(extract.issues), output / "tables" / "01_quality_counts.csv")
    _write(_issue_details(extract.issues), output / "tables" / "01_quality_details.csv")
    _write(_hierarchy_table(panel), output / "tables" / "01_hierarchy_eligibility.csv")
    _write_json(_self_consumption_break(panel), output / "tables" / "01_self_consumption_break.json")
    _write_json(
        {
            "source_accounting_tolerance_mwh": DEFAULT_ACCOUNTING_TOLERANCE_MWH,
            "forecast_coherence_tolerance": FORECAST_COHERENCE_TOLERANCE,
            "published_identity": (
                "derived_accounting_status compares published GrossConsumptionMWh with the sum of "
                "non-null addends. A closed identity is not an independent measurement of demand."
            ),
            "constructed_identity": (
                "Domestic production residual equals reported central, local, commercial, hydro and "
                "unknown production when the same null addends are omitted. That equality is algebraic."
            ),
        },
        output / "tables" / "01_identity_tolerances.json",
    )
    caption = _caption(
        "Settlement hours present and hours in the Danish calendar",
        "Delivery intervals",
        panel,
        "hours",
        source=SETTLEMENT_SOURCE,
        note="Each bar is one local year. The count is settlement hours, not coverage rows.",
    )
    coverage_bars(coverage, output / "figures" / "01_coverage.png", caption)
    print("chapter 1: measurement")


def chapter_structure(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    annual = _annual(panel)
    _write(annual, output / "tables" / "02_annual_energy.csv")
    cutoff = _cutoff(panel)
    ytd = year_to_date_energy(panel, cutoff) if cutoff is not None else pd.DataFrame()
    _write(ytd, output / "tables" / "02_ytd_energy.csv")
    profiles = _stack(
        calendar_mean(panel, role, column, "local_month")
        for role in DESCRIPTIVE_ROLES
        for column in ("offshore_mwh", "onshore_mwh", "solar_size_mwh", "gross_consumption_mwh")
    )
    hours = _stack(
        calendar_mean(panel, role, column, "local_hour")
        for role in DESCRIPTIVE_ROLES
        for column in ("offshore_mwh", "onshore_mwh", "solar_size_mwh")
    )
    _write(profiles, output / "tables" / "02_monthly_means.csv")
    _write(hours, output / "tables" / "02_diurnal_means.csv")
    rolling = _stack(
        rolling_twelve_month_energy(panel, column)
        for column in ("offshore_mwh", "onshore_mwh", "solar_size_mwh", "gross_consumption_mwh")
    )
    _write(rolling, output / "tables" / "02_rolling_12m.csv")
    _write(six_category_composition(panel), output / "tables" / "02_six_category_composition.csv")
    annual_generation(
        annual,
        output / "figures" / "02_annual_generation.png",
        _caption(
            "Reported generation in complete local years",
            "Energy",
            _complete_calendar_hours(panel),
            "GWh",
            source=SETTLEMENT_SOURCE,
            note="Partial years are omitted. Sums are observed energy and are not annualised.",
        ),
    )
    ytd_generation(
        ytd,
        output / "figures" / "02_ytd_generation.png",
        _caption(
            "Offshore, onshore and solar through the common cutoff",
            "Energy",
            _ytd_hours(panel, cutoff),
            "GWh",
            source=SETTLEMENT_SOURCE,
            note="The cutoff is the latest fully observed Danish local day. Sums are not annualised.",
        ),
    )
    diurnal_profiles(
        hours,
        output / "figures" / "02_diurnal.png",
        _caption(
            "Mean observed generation by clock hour and sample role",
            "Mean energy",
            panel,
            "MWh",
            source=SETTLEMENT_SOURCE,
            note="Each line is one sample role. Roles are not connected.",
        ),
    )
    print("chapter 2: structure")


def chapter_residual(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    matched = panel.dropna(subset=["rl_zone_mwh", "price_eur"])
    bins = binned_conditional_prices(matched["rl_zone_mwh"], matched["price_eur"])
    _write(bins, output / "tables" / "03_zone_price_bins.csv")
    seasonal = []
    for season, group in matched.groupby("season", sort=False):
        table = binned_conditional_prices(group["rl_zone_mwh"], group["price_eur"])
        if table.empty:
            continue
        table.insert(0, "season", season)
        seasonal.append(table)
    _write(
        pd.concat(seasonal, ignore_index=True) if seasonal else pd.DataFrame(),
        output / "tables" / "03_zone_price_by_season.csv",
    )
    by_hour = []
    for hour, group in matched.groupby("local_hour", sort=True):
        table = binned_conditional_prices(group["rl_zone_mwh"], group["price_eur"])
        if table.empty:
            continue
        table.insert(0, "local_hour", int(hour))
        by_hour.append(table)
    _write(
        pd.concat(by_hour, ignore_index=True) if by_hour else pd.DataFrame(),
        output / "tables" / "03_zone_price_by_hour.csv",
    )
    by_year = []
    for year, group in matched.groupby("local_year", sort=True):
        table = binned_conditional_prices(group["rl_zone_mwh"], group["price_eur"])
        if table.empty:
            continue
        table.insert(0, "local_year", int(year))
        by_year.append(table)
    _write(
        pd.concat(by_year, ignore_index=True) if by_year else pd.DataFrame(),
        output / "tables" / "03_zone_price_by_year.csv",
    )
    identity = {role: domestic_identity_check(panel, role) for role in DESCRIPTIVE_ROLES}
    _write_json(
        {
            "primary_measure": "zone residual demand",
            "formula": "grid consumption - offshore wind - onshore wind - solar size classes",
            "exchanges_subtracted": False,
            "domestic_production_residual": identity,
            "matched_hours": int(len(matched)),
            "zone_undefined_hours": int((panel["rl_zone_status"] == "undefined").sum()) if not panel.empty else 0,
            "gross_based_defined_hours": int((panel["rl_gross_based_status"] == "defined").sum())
            if not panel.empty
            else 0,
            "not_spliced": (
                "Hours without commercial self-consumption stay out of the zone series. "
                "The gross-based residual is stored separately."
            ),
            "interpretation": (
                "The bin curve is an empirical association. It is not the Nord Pool bid stack "
                "and it is not a causal supply curve. No monotonicity constraint is imposed."
            ),
        },
        output / "tables" / "03_residual_notes.json",
    )
    plot_frame = matched.loc[:, ["rl_zone_mwh", "price_eur"]].rename(columns={"rl_zone_mwh": "residual_mwh"})
    residual_note = "Hours with a defined zone residual and a hourly day-ahead price."
    residual_hexbin(
        plot_frame,
        output / "figures" / "03_zone_hexbin.png",
        _caption(
            "Matched hours of zone residual demand and the day-ahead price",
            "Joint distribution",
            matched,
            "hours",
            source=MATCHED_SOURCE,
            note=residual_note,
        ),
    )
    quantile_curves(
        bins,
        output / "figures" / "03_zone_quantiles.png",
        _caption(
            "Empirical P10, P50 and P90 inside 500 MWh bins",
            "Conditional price",
            matched,
            "EUR/MWh",
            source=MATCHED_SOURCE,
            note=residual_note,
        ),
    )
    print("chapter 3: residual demand")


def chapter_capture(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    technologies = (
        ("offshore", "offshore_mwh"),
        ("onshore", "onshore_mwh"),
        ("solar", "solar_size_mwh"),
    )
    frames = [capture_frame(panel, technology=name, generation_column=column) for name, column in technologies]
    annual = [
        capture_frame(panel, technology=name, generation_column=column, group_columns=("local_year",))
        for name, column in technologies
    ]
    monthly = [
        capture_frame(panel, technology=name, generation_column=column, group_columns=("local_year", "local_month"))
        for name, column in technologies
    ]
    clock = [
        capture_frame(panel, technology=name, generation_column=column, group_columns=("local_hour",))
        for name, column in technologies
    ]
    _write(_stack(frames), output / "tables" / "04_capture_sample.csv")
    annual_table = _stack(annual)
    _write(annual_table, output / "tables" / "04_capture_by_year.csv")
    _write(_stack(monthly), output / "tables" / "04_capture_by_month.csv")
    _write(_stack(clock), output / "tables" / "04_capture_by_hour.csv")
    matched_prices = panel.loc[panel["price_eur"].notna()] if not panel.empty else panel
    capture_spreads(
        annual_table,
        output / "figures" / "04_capture_spread.png",
        _caption(
            "Capture spread by technology and year",
            "Capture price minus the reference price on the same hours",
            matched_prices,
            "EUR/MWh",
            source=MATCHED_SOURCE,
            note=(
                "Settlement hours with a day-ahead price. Not the price-only sample. "
                "After 1 October 2025 an hourly price is a market-value proxy."
            ),
        ),
    )
    print("chapter 4: renewable value")


def chapter_coupling(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    _write(exchange_availability(panel), output / "tables" / "05_exchange_availability.csv")
    _write(
        _stack(exchange_series_by_year(panel, role) for role in DESCRIPTIVE_ROLES),
        output / "tables" / "05_exchange_by_series.csv",
    )
    _write(
        _stack(exchange_by_residual_bin(panel, role) for role in DESCRIPTIVE_ROLES),
        output / "tables" / "05_exchange_by_zone_bin.csv",
    )
    _write_json(
        {
            "sign": "Positive exchange is import into DK1.",
            "unavailable_fields": "A null interconnector is omitted. It is not added as zero.",
            "great_britain": (
                "The first non-null hour is the minimum timestamp in 05_exchange_availability.csv. "
                "That timestamp is an observed availability boundary, not a commissioning date."
            ),
            "utilisation": "Interconnector utilisation is not calculated. Capacity is not in this warehouse.",
            "endogenous": "Realised exchange is an outcome of the coupled market.",
            "sample_note": catalog.get("latest_settlement_local"),
        },
        output / "tables" / "05_coupling_notes.json",
    )
    print("chapter 5: market coupling")


def chapter_prices(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    prices = (
        extract.prices.loc[extract.prices["descriptive_included"]].copy()
        if not extract.prices.empty
        else extract.prices
    )
    by_year = _price_groups(prices, "local_year")
    by_month = _price_groups(prices, ("local_year", "local_month"))
    _write(by_year, output / "tables" / "06_price_by_year.csv")
    _write(by_month, output / "tables" / "06_price_by_month.csv")
    clock = _stack(price_by_clock(prices, role, "local_hour") for role in DESCRIPTIVE_ROLES)
    weekday = _stack(price_by_clock(prices, role, "local_dow") for role in DESCRIPTIVE_ROLES)
    _write(clock, output / "tables" / "06_price_by_hour.csv")
    _write(weekday, output / "tables" / "06_price_by_weekday.csv")
    episodes = {role: negative_episode_table(prices, role) for role in DESCRIPTIVE_ROLES}
    _write_json(
        {"hourly_episodes": episodes, "interval": "exact consecutive UTC hours"}, output / "tables" / "06_episodes.json"
    )
    curve = price_duration_curve(prices["price_eur"] if not prices.empty else pd.Series(dtype=float))
    _write(curve, output / "tables" / "06_price_duration.csv")
    quarters = _quarter_frame(extract.quarters)
    _write(quarters["spans"], output / "tables" / "06_quarter_hour_spans.csv")
    _write_json(quarters["summary"], output / "tables" / "06_quarter_hour_summary.json")
    price_duration(
        curve,
        output / "figures" / "06_price_duration.png",
        _caption(
            "Price duration of complete hourly EUR prices",
            "Day-ahead price",
            prices,
            "EUR/MWh",
            source=PRICE_SOURCE,
            note="Each point is one complete hourly price. Native quarter-hour extremes are a separate table.",
        ),
    )
    print("chapter 6: prices")


def chapter_forecastability(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    panel = descriptive_panel(extract.panel)
    columns = ("offshore_mwh", "onshore_mwh", "solar_size_mwh", "gross_consumption_mwh", "rl_zone_mwh")
    dependence = _stack(series_dependence(panel, role, columns) for role in DESCRIPTIVE_ROLES)
    _write(dependence, output / "tables" / "07_autocorrelation.csv")
    adjusted_rows: list[dict[str, object]] = []
    if not panel.empty:
        residual = remove_calendar_means(panel, "offshore_mwh")
        for item in lag_correlation(panel["hour_utc"], residual, PHYSICAL_LAGS):
            adjusted_rows.append({"column": "offshore_mwh_calendar_adjusted", **item})
    _write(pd.DataFrame(adjusted_rows), output / "tables" / "07_deseasonalised_autocorrelation.csv")
    _write(
        _stack(
            cross_dependence(panel, role, ("offshore_mwh", "onshore_mwh", "solar_size_mwh"))
            for role in DESCRIPTIVE_ROLES
        ),
        output / "tables" / "07_cross_dependence.csv",
    )
    _write(
        _stack(variance_by_year(panel, role, columns) for role in DESCRIPTIVE_ROLES),
        output / "tables" / "07_dispersion_by_year.csv",
    )
    nodes = [
        {
            "name": node.name,
            "level": node.level,
            "parent": node.parent,
            "columns": list(node.columns),
            "total_domestic_generation": False,
        }
        for node in renewable_hierarchy_nodes()
    ]
    _write_json(
        {
            "nodes": nodes,
            "proposals": [
                {
                    "name": item.name,
                    "supported": item.supported,
                    "top": item.top_description,
                    "reason": item.reason,
                }
                for item in hierarchy_proposals()
            ],
            "coherence_tolerance": FORECAST_COHERENCE_TOLERANCE,
            "benchmarks": [
                "A later day-ahead model can use DK1 prices for delivery before the origin.",
                "Calendar features of the delivery timestamp are eligible.",
                "Realised delivery-day settlement and flows are not eligible at 11:00 Europe/Copenhagen D-1.",
                "ForecastDayAhead is not eligible at that origin.",
                "No historical forecast vintage is manufactured in this chapter.",
                "No forecasting model is fit.",
            ],
            "persistence_note": (
                "Autocorrelations describe ex-post settlement. "
                "They are not the information set at 11:00 Europe/Copenhagen on D-1."
            ),
        },
        output / "tables" / "07_hierarchy_and_benchmarks.json",
    )
    plot_rows = dependence.loc[dependence["column"] == "offshore_mwh"] if not dependence.empty else dependence
    offshore_hours = panel.loc[panel["offshore_mwh"].notna()] if not panel.empty else panel
    autocorrelation_bars(
        plot_rows,
        output / "figures" / "07_offshore_persistence.png",
        _caption(
            "Offshore wind correlation at exact UTC lags",
            "Pearson correlation",
            offshore_hours,
            "1",
            source=SETTLEMENT_SOURCE,
            note=(
                "One group of bars per sample role. Ex-post settlement, "
                "not the 11:00 Europe/Copenhagen D-1 information set."
            ),
        ),
    )
    print("chapter 7: forecastability")


def _open(*, clear_outputs: bool) -> tuple[ResearchExtract | None, Path | None, int]:
    try:
        extract = load_extract()
    except FileNotFoundError as exc:
        print(str(exc))
        return None, None, 1
    except StaleAnalyticalDataError as exc:
        print(str(exc))
        print("Run dk1 transform before the research chapters.")
        return None, None, 1
    output = OUTPUT_DIR
    if clear_outputs and output.exists():
        for path in output.rglob("*"):
            if path.is_file():
                path.unlink()
    (output / "tables").mkdir(parents=True, exist_ok=True)
    (output / "figures").mkdir(parents=True, exist_ok=True)
    if extract.panel.empty and extract.prices.empty:
        print("The warehouse has no settlement hours and no hourly prices.")
        return None, None, 0
    return extract, output, 0


def _catalog(extract: ResearchExtract) -> dict[str, Any]:
    physical = descriptive_panel(extract.panel)
    prices = extract.prices.loc[extract.prices["descriptive_included"]] if not extract.prices.empty else extract.prices
    matched = physical.loc[physical["price_eur"].notna()] if not physical.empty else physical
    price_index = set(prices["hour_utc"]) if not prices.empty else set()
    physical_index = set(physical["hour_utc"]) if not physical.empty else set()
    coverage_rows = []
    if not physical.empty:
        for year, group in physical.groupby("local_year", sort=True):
            coverage_rows.append(year_coverage(int(year), int(group["hour_utc"].nunique())))
    coverage_rows = fill_year_span(coverage_rows)
    return {
        "descriptive_from_local": "2020-01-01",
        "includes_2025_and_2026": True,
        "examined_2026_is_untouched_holdout": False,
        "sample_roles_retained": list(DESCRIPTIVE_ROLES) + ["boundary"],
        "physical_hours": int(len(physical)),
        "price_hours": int(len(prices)),
        "matched_hours": int(len(matched)),
        "price_only_hours": int(len(price_index - physical_index)),
        "physical_only_hours": int(len(physical_index - price_index)),
        "latest_settlement_local": None if physical.empty else str(physical["local_date"].max()),
        "latest_price_local": None if prices.empty else str(prices["local_date"].max()),
        "latest_settlement_utc": None if physical.empty else physical["hour_utc"].max().isoformat(),
        "latest_price_utc": None if prices.empty else prices["hour_utc"].max().isoformat(),
        "coverage_by_year": coverage_rows,
        "boundary_hours_excluded_from_description": int((extract.panel["sample_role"] == "boundary").sum())
        if not extract.panel.empty
        else 0,
    }


def _descriptive_coverage(panel: pd.DataFrame) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    rows = []
    for year, group in panel.groupby("local_year", sort=True):
        item = year_coverage(int(year), int(group["hour_utc"].nunique()))
        item["sample_role"] = str(group["sample_role"].iloc[0])
        rows.append(item)
    return pd.DataFrame(fill_year_span(rows))


def _missing_settlement(extract: ResearchExtract) -> pd.DataFrame:
    observed = []
    if not extract.panel.empty:
        observed = [pd.Timestamp(value).to_pydatetime() for value in extract.panel["hour_utc"]]
    windows: list[tuple[date, date]] = []
    for run in extract.runs:
        if run.get("dataset") != "ProductionConsumptionSettlement" or not run.get("promoted"):
            continue
        start = _as_date(run.get("local_start"))
        end = _as_date(run.get("local_end_exclusive"))
        if start is not None and end is not None:
            windows.append((start, end))
    found = missing_delivery_hours(observed, windows)
    expectations: dict[str, str] = {}
    for issue in extract.issues:
        if issue.get("issue_type") != "missing_delivery_interval":
            continue
        if issue.get("dataset") not in {None, "ProductionConsumptionSettlement"}:
            continue
        stamp = issue.get("delivery_utc")
        if stamp is None:
            continue
        expectations[_stamp(stamp)] = str(issue.get("expectation"))
    if found.empty:
        return found
    found["warehouse_expectation"] = found["hour_utc"].map(lambda value: expectations.get(_stamp(value)))
    return found


def _self_consumption_break(panel: pd.DataFrame) -> dict[str, Any]:
    if panel.empty:
        return {"hours": 0}
    stamps = pd.to_datetime(panel["hour_utc"], utc=True)
    after = stamps >= COMMERCIAL_SELF_CONSUMPTION_END_UTC
    before = ~after

    def _side(mask: pd.Series) -> dict[str, int]:
        group = panel.loc[mask]
        return {
            "hours": int(len(group)),
            "commercial_self_null": int(group["commercial_self_mwh"].isna().sum()) if not group.empty else 0,
            "zone_defined": int((group["rl_zone_status"] == "defined").sum()) if not group.empty else 0,
            "gross_based_defined": int((group["rl_gross_based_status"] == "defined").sum()) if not group.empty else 0,
        }

    return {
        "commercial_self_consumption_ends_utc": COMMERCIAL_SELF_CONSUMPTION_END_UTC.isoformat(),
        "before": _side(before),
        "on_or_after": _side(after),
        "treatment": (
            "Null commercial self-consumption is not filled with zero. "
            "Zone residual demand stops. The gross-based residual is not appended to it."
        ),
    }


def _hierarchy_table(panel: pd.DataFrame) -> pd.DataFrame:
    rows = []
    complete = pd.Series(dtype=bool)
    if not panel.empty:
        complete = panel.loc[:, list(RENEWABLE_COLUMNS)].notna().all(axis=1)
    for node in renewable_hierarchy_nodes():
        rows.append(
            {
                "name": node.name,
                "level": node.level,
                "parent": node.parent,
                "bottom_count": 7 if node.name == "renewable" else len(node.columns),
                "hours_all_bottoms_observed": int(complete.sum()) if node.level == "aggregate" else None,
                "descriptive_hours": int(len(panel)),
                "supported_as_total_generation": False,
            }
        )
    for proposal in hierarchy_proposals():
        rows.append(
            {
                "name": proposal.name,
                "level": "proposal",
                "parent": None,
                "bottom_count": len(proposal.bottom_columns),
                "hours_all_bottoms_observed": None,
                "descriptive_hours": int(len(panel)),
                "supported_as_total_generation": False,
                "supported_hierarchy": proposal.supported,
                "reason": proposal.reason,
            }
        )
    return pd.DataFrame(rows)


def _annual(panel: pd.DataFrame) -> pd.DataFrame:
    frames = [annual_component_energy(panel, role) for role in DESCRIPTIVE_ROLES]
    frames = [frame for frame in frames if not frame.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _price_groups(prices: pd.DataFrame, by: str | tuple[str, ...]) -> pd.DataFrame:
    if prices.empty:
        return pd.DataFrame()
    columns = (by,) if isinstance(by, str) else by
    rows = []
    for key, group in prices.groupby(list(columns), sort=True):
        shape = price_shape(group["price_eur"].to_numpy(dtype=float))
        keys = key if isinstance(key, tuple) else (key,)
        row: dict[str, object] = dict(zip(columns, keys, strict=True))
        row.update(shape)
        row["sample"] = "price_only_panel"
        rows.append(row)
    return pd.DataFrame(rows)


def _quarter_frame(quarters: list[dict[str, Any]]) -> dict[str, Any]:
    if not quarters:
        return {"spans": pd.DataFrame(), "summary": {"quarter_rows": 0}}
    instants = []
    values = []
    for row in quarters:
        stamp = row.get("time_utc")
        if stamp is None:
            continue
        instants.append(pd.Timestamp(stamp).to_pydatetime())
        values.append(row.get("day_ahead_price_eur"))
    spans = within_hour_quarter_spans(instants, values)
    finite = [float(value) for value in values if value is not None and pd.notna(value)]
    hourly_extremes = {
        "complete_hours": int(spans["complete"].sum()) if not spans.empty else 0,
        "median_within_hour_range_eur_mwh": None
        if spans.empty or not bool(spans["complete"].any())
        else float(spans.loc[spans["complete"], "range_eur_mwh"].median()),
    }
    native = price_shape(pd.Series(finite).to_numpy()) if finite else {"n": 0}
    episodes = negative_price_episodes(
        pd.Series(instants),
        pd.Series(values, dtype=float),
        step=timedelta(minutes=15),
    )
    return {
        "spans": spans,
        "summary": {
            "quarter_rows": len(instants),
            "native_price": native,
            "negative_quarter_episodes": len(episodes),
            "hourly_average_versus_native": hourly_extremes,
            "reform_effect": (
                "Native quarter-hour extremes are reported separately from hourly averages. "
                "The comparison is descriptive. It is not an estimate of the resolution reform."
            ),
        },
    }


def _issue_counts(issues: list[dict[str, Any]]) -> pd.DataFrame:
    counts = Counter((issue.get("severity"), issue.get("issue_type"), issue.get("affected_fields")) for issue in issues)
    return pd.DataFrame(
        [
            {"severity": severity, "issue_type": issue_type, "affected_fields": fields, "count": count}
            for (severity, issue_type, fields), count in sorted(counts.items(), key=lambda item: str(item[0]))
        ]
    )


def _issue_details(issues: list[dict[str, Any]]) -> pd.DataFrame:
    rows = []
    for issue in issues:
        if issue.get("issue_type") not in DETAIL_ISSUE_TYPES:
            continue
        rows.append(
            {
                "issue_type": issue.get("issue_type"),
                "severity": issue.get("severity"),
                "expectation": issue.get("expectation"),
                "affected_fields": issue.get("affected_fields"),
                "delivery_utc": None if issue.get("delivery_utc") is None else _stamp(issue.get("delivery_utc")),
                "message": issue.get("message"),
            }
        )
    return pd.DataFrame(rows)


def _caption(
    title: str,
    quantity: str,
    observations: pd.DataFrame,
    unit: str,
    *,
    source: str,
    note: str = "",
) -> str:
    """Describe the hours passed in. Aggregated table rows are not the count."""

    start, end = _observation_span(observations)
    return figure_caption(
        title=title,
        quantity=quantity,
        start=start,
        end=end,
        observations=int(len(observations)),
        unit=unit,
        source=source,
        note=note,
    )


def _observation_span(frame: pd.DataFrame) -> tuple[str, str]:
    if frame.empty or "local_date" not in frame.columns:
        return "n/a", "n/a"
    days = pd.to_datetime(frame["local_date"]).dt.date
    return str(days.min()), str(days.max())


def _complete_calendar_hours(panel: pd.DataFrame) -> pd.DataFrame:
    """Settlement hours in local years that contain every expected UTC hour."""

    if panel.empty:
        return panel
    keep: list[int] = []
    for year, group in panel.groupby("local_year"):
        coverage = year_coverage(int(year), int(group["hour_utc"].nunique()))
        if coverage["calendar_label"] == "complete_calendar_year":
            keep.append(int(year))
    return panel.loc[panel["local_year"].isin(keep)].copy()


def _ytd_hours(panel: pd.DataFrame, cutoff: date | None) -> pd.DataFrame:
    if panel.empty or cutoff is None:
        return panel.iloc[0:0]
    local_days = pd.to_datetime(panel["local_date"]).dt.date
    mask = local_days.map(lambda day: in_common_ytd(day, cutoff))
    return panel.loc[mask.to_numpy()].copy()


def _cutoff(panel: pd.DataFrame) -> date | None:
    if panel.empty or "hour_utc" not in panel.columns:
        return None
    stamps = [pd.Timestamp(value).to_pydatetime() for value in panel["hour_utc"]]
    return latest_complete_local_day(stamps)


def format_utc(moment: datetime) -> str:
    """ISO-8601 timestamp in UTC."""

    if moment.tzinfo is None:
        raise ValueError("generated_at_utc requires a timezone-aware timestamp")
    return moment.astimezone(UTC).isoformat()


def _write_manifest(extract: ResearchExtract, output: Path, catalog: dict[str, Any]) -> None:
    _write_json(
        {
            "generated_at_utc": format_utc(datetime.now(UTC)),
            "retrieval_time_max_utc": None
            if extract.retrieved_at_max is None
            else extract.retrieved_at_max.isoformat(),
            "freshness": extract.freshness,
            "catalog": catalog,
            "model_fitted": False,
            "schema": "research/outputs/schema.json",
        },
        output / "manifest.json",
    )


def _print_catalog(catalog: dict[str, Any]) -> None:
    print(
        "sample "
        f"physical={catalog['physical_hours']} "
        f"price={catalog['price_hours']} "
        f"matched={catalog['matched_hours']} "
        f"price_only={catalog['price_only_hours']} "
        f"latest_settlement={catalog['latest_settlement_local']} "
        f"latest_price={catalog['latest_price_local']}"
    )
    for row in catalog["coverage_by_year"]:
        print(
            f"year {row['local_year']} observed={row['observed_hours']} "
            f"expected={row['expected_hours']} label={row['calendar_label']}"
        )


def _stack(frames) -> pd.DataFrame:
    ready = [frame for frame in frames if frame is not None and not frame.empty]
    if not ready:
        return pd.DataFrame()
    return pd.concat(ready, ignore_index=True)


def _write(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False)


def _write_json(payload: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=_json_default) + "\n", encoding="utf-8")


def _json_default(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    raise TypeError(f"cannot serialise {type(value).__name__}")


def _as_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    if not text or text == "None":
        return None
    return date.fromisoformat(text[:10])


def _stamp(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return str(value)
