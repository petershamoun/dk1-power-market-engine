"""Tables for the five ex-post studies.

Functions aggregate an already built panel. They do not download data and they
do not fit a forecasting model. A partial year is labelled incomplete and is
not described as annual generation.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from dk1_power.research.definitions import (
    HIGH_PRICE_EUR,
    expected_hour_count,
    is_high_price,
)
from dk1_power.research.panel import component_columns
from dk1_power.research.statistics import (
    binned_conditional_prices,
    change_summary,
    correlation_at_exact_lags,
    episode_summary,
    exact_hour_changes,
    negative_price_episodes,
    pairwise_correlation,
    price_shape,
)

PHYSICAL_LAGS = (1, 2, 24, 48, 168)
ENERGY_COLUMNS = (
    "offshore_mwh",
    "onshore_mwh",
    "solar_size_mwh",
    "solar_self_mwh",
    "commercial_self_mwh",
    "central_power_mwh",
    "local_power_mwh",
    "commercial_power_mwh",
    "hydro_power_mwh",
    "unknown_prod_mwh",
    "gross_consumption_mwh",
    "wind_mwh",
    "dispatchable_mwh",
)
EXCHANGE_COLUMNS = (
    "exchange_no_mwh",
    "exchange_se_mwh",
    "exchange_ge_mwh",
    "exchange_nl_mwh",
    "exchange_gb_mwh",
    "exchange_great_belt_mwh",
)


def _role(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    if panel.empty:
        return panel
    return panel.loc[panel["sample_role"] == role].copy()


def complete_year_panel(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    """Hours in local years whose settlement coverage matches the calendar.

    A probe day in an otherwise missing year stays in the coverage table and
    does not enter a seasonal profile, a price distribution, or an annual total.
    """

    subset = _role(panel, role)
    if subset.empty:
        return subset
    coverage = coverage_by_year(subset)
    complete = coverage.loc[coverage["complete_year"], "local_year"]
    years = {int(year) for year in complete}
    if not years:
        return subset.iloc[0:0].copy()
    return subset.loc[subset["local_year"].isin(years)].copy()


def coverage_by_year(panel: pd.DataFrame) -> pd.DataFrame:
    """Observed settlement hours against the hours in each Danish local year."""

    if panel.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for (role, year), group in panel.groupby(["sample_role", "local_year"], sort=True):
        year_number = int(year)
        start = date(year_number, 1, 1)
        end = date(year_number + 1, 1, 1)
        expected = expected_hour_count(start, end)
        observed = int(group["hour_utc"].nunique())
        rows.append(
            {
                "sample_role": role,
                "local_year": year_number,
                "observed_hours": observed,
                "expected_hours": expected,
                "missing_hours": expected - observed,
                "complete_year": observed == expected,
            }
        )
    return pd.DataFrame(rows)


def null_rates(panel: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for (role, year), group in panel.groupby(["sample_role", "local_year"], sort=True):
        for column in columns:
            if column not in group:
                continue
            nulls = int(group[column].isna().sum())
            rows.append(
                {
                    "sample_role": role,
                    "local_year": int(year),
                    "column": column,
                    "hours": int(len(group)),
                    "null_hours": nulls,
                    "null_share": nulls / len(group) if len(group) else None,
                }
            )
    return pd.DataFrame(rows)


def accounting_status_counts(panel: pd.DataFrame) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    frame = (
        panel.groupby(["sample_role", "local_year", "accounting_status"], dropna=False).size().reset_index(name="hours")
    )
    return frame.sort_values(["sample_role", "local_year", "accounting_status"]).reset_index(drop=True)


def annual_component_energy(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    """Sum of observed MWh. ``complete_component_year`` requires a full local year and no nulls."""

    subset = _role(panel, role)
    if subset.empty:
        return pd.DataFrame()
    coverage = coverage_by_year(subset).set_index("local_year")
    rows: list[dict[str, object]] = []
    labels = component_columns()
    for year, group in subset.groupby("local_year", sort=True):
        year_number = int(year)
        complete_hours = bool(coverage.loc[year_number, "complete_year"]) if year_number in coverage.index else False
        for column in ENERGY_COLUMNS:
            series = group[column]
            finite = series.dropna()
            nulls = int(series.isna().sum())
            rows.append(
                {
                    "sample_role": role,
                    "local_year": year_number,
                    "column": column,
                    "label": labels.get(column, column),
                    "energy_mwh": None if finite.empty else float(finite.sum()),
                    "energy_gwh": None if finite.empty else float(finite.sum()) / 1000.0,
                    "observed_hours": int(finite.shape[0]),
                    "null_hours": nulls,
                    "complete_component_year": complete_hours and nulls == 0,
                }
            )
    return pd.DataFrame(rows)


def calendar_mean(panel: pd.DataFrame, role: str, column: str, by: str) -> pd.DataFrame:
    """Mean MWh per hour by month or by local clock hour. Null hours are omitted."""

    if by not in {"local_month", "local_hour", "season"}:
        raise ValueError("by must be local_month, local_hour, or season")
    subset = _role(panel, role)
    if subset.empty or column not in subset:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for key, group in subset.groupby(by, sort=True):
        series = group[column].dropna()
        rows.append(
            {
                "sample_role": role,
                "column": column,
                by: key,
                "mean_mwh": None if series.empty else float(series.mean()),
                "hours": int(series.shape[0]),
            }
        )
    return pd.DataFrame(rows)


def domestic_identity_check(panel: pd.DataFrame, role: str) -> dict[str, float | int | None]:
    """Compare domestic residual load with reported non-renewable production.

    When the published identity closes, domestic residual load equals central
    + local + commercial + hydro + unknown, plus the stored accounting
    discrepancy. The returned gap is that difference minus the discrepancy.
    """

    subset = _role(panel, role)
    if subset.empty:
        return {"n": 0}
    status = subset["rl_domestic_status"].isin(["defined", "defined_with_exchange_omissions"])
    usable = subset.loc[status].dropna(subset=["rl_domestic_mwh", "dispatchable_mwh", "accounting_discrepancy_mwh"])
    if usable.empty:
        return {"n": 0}
    gap = usable["rl_domestic_mwh"] - usable["dispatchable_mwh"] - usable["accounting_discrepancy_mwh"]
    absolute = gap.abs()
    return {
        "n": int(len(usable)),
        "median_abs_gap_mwh": float(absolute.median()),
        "max_abs_gap_mwh": float(absolute.max()),
        "share_within_1e-6": float(np.mean(absolute < 1e-6)),
        "share_within_0_001": float(np.mean(absolute <= 0.001)),
    }


def residual_price_table(panel: pd.DataFrame, role: str, residual_column: str) -> pd.DataFrame:
    subset = _role(panel, role)
    if subset.empty:
        return pd.DataFrame()
    return binned_conditional_prices(subset[residual_column], subset["price_eur"])


def residual_price_by_season(panel: pd.DataFrame, role: str, residual_column: str) -> pd.DataFrame:
    subset = _role(panel, role)
    frames: list[pd.DataFrame] = []
    if subset.empty:
        return pd.DataFrame()
    for season, group in subset.groupby("season", sort=False):
        table = binned_conditional_prices(group[residual_column], group["price_eur"])
        if table.empty:
            continue
        table.insert(0, "season", season)
        frames.append(table)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def exchange_availability(panel: pd.DataFrame) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for column in EXCHANGE_COLUMNS:
        series = panel[["hour_utc", "local_year", "sample_role", column]].copy()
        observed = series.loc[series[column].notna()]
        rows.append(
            {
                "column": column,
                "observed_hours": int(len(observed)),
                "null_hours": int(series[column].isna().sum()),
                "first_observed_utc": None if observed.empty else observed["hour_utc"].min().isoformat(),
                "last_observed_utc": None if observed.empty else observed["hour_utc"].max().isoformat(),
                "exact_zero_hours": int(np.sum(np.isclose(observed[column].to_numpy(dtype=float), 0.0)))
                if not observed.empty
                else 0,
                "import_hours": int(np.sum(observed[column].to_numpy(dtype=float) > 0.0)) if not observed.empty else 0,
                "export_hours": int(np.sum(observed[column].to_numpy(dtype=float) < 0.0)) if not observed.empty else 0,
            }
        )
    return pd.DataFrame(rows)


def exchange_series_by_year(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    """Import, export and exact-zero shares for each series on its own observed hours.

    A null does not enter the shares and is not counted as zero. The five-cable
    foreign sum is not used, so a null Great Britain series does not remove
    Norway, Sweden, Germany or Great Belt from this table.
    """

    subset = _role(panel, role)
    if subset.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for year, group in subset.groupby("local_year", sort=True):
        for column in EXCHANGE_COLUMNS:
            observed = group[column].dropna().to_numpy(dtype=float)
            count = int(observed.size)
            rows.append(
                {
                    "local_year": int(year),
                    "column": column,
                    "hours": int(len(group)),
                    "observed_hours": count,
                    "null_hours": int(group[column].isna().sum()),
                    "import_share": None if count == 0 else float(np.mean(observed > 0.0)),
                    "export_share": None if count == 0 else float(np.mean(observed < 0.0)),
                    "exact_zero_share": None if count == 0 else float(np.mean(np.isclose(observed, 0.0))),
                    "median_mwh": None if count == 0 else float(np.median(observed)),
                    "mean_mwh": None if count == 0 else float(np.mean(observed)),
                }
            )
    return pd.DataFrame(rows)


def exchange_by_year(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    subset = _role(panel, role)
    if subset.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for year, group in subset.groupby("local_year", sort=True):
        foreign = group["net_foreign_exchange_mwh"].dropna()
        total = group["net_exchange_including_great_belt_mwh"].dropna()
        rows.append(
            {
                "local_year": int(year),
                "hours": int(len(group)),
                "foreign_observed_hours": int(foreign.shape[0]),
                "foreign_mean_mwh": None if foreign.empty else float(foreign.mean()),
                "foreign_import_share": None if foreign.empty else float(np.mean(foreign > 0)),
                "foreign_export_share": None if foreign.empty else float(np.mean(foreign < 0)),
                "all_exchange_observed_hours": int(total.shape[0]),
                "all_exchange_mean_mwh": None if total.empty else float(total.mean()),
            }
        )
    return pd.DataFrame(rows)


def exchange_by_price_regime(panel: pd.DataFrame, role: str) -> pd.DataFrame:
    """Median signed foreign exchange in negative, ordinary, and high-price hours.

    Association only. Realised flows are endogenous.
    """

    subset = _role(panel, role).dropna(subset=["price_eur", "net_foreign_exchange_mwh"])
    if subset.empty:
        return pd.DataFrame()
    labels = np.where(
        subset["price_eur"] < 0.0,
        "negative_price",
        np.where(subset["price_eur"].map(is_high_price), "high_price", "other"),
    )
    subset = subset.assign(price_regime=labels)
    rows: list[dict[str, object]] = []
    for regime, group in subset.groupby("price_regime", sort=True):
        flows = group["net_foreign_exchange_mwh"]
        rows.append(
            {
                "price_regime": regime,
                "threshold_note": f"high means price >= {HIGH_PRICE_EUR:.0f} EUR/MWh",
                "hours": int(len(group)),
                "median_net_foreign_mwh": float(flows.median()),
                "mean_net_foreign_mwh": float(flows.mean()),
                "import_share": float(np.mean(flows > 0)),
            }
        )
    return pd.DataFrame(rows)


def exchange_by_residual_bin(
    panel: pd.DataFrame,
    role: str,
    residual_column: str = "rl_zone_mwh",
) -> pd.DataFrame:
    from dk1_power.research.definitions import bin_left_edge

    subset = _role(panel, role).dropna(subset=[residual_column, "net_foreign_exchange_mwh"])
    if subset.empty:
        return pd.DataFrame()
    subset = subset.assign(bin_left_mwh=subset[residual_column].map(lambda value: bin_left_edge(float(value))))
    rows: list[dict[str, object]] = []
    for left, group in subset.groupby("bin_left_mwh", sort=True):
        flows = group["net_foreign_exchange_mwh"]
        rows.append(
            {
                "bin_left_mwh": float(left),
                "bin_right_mwh": float(left) + 500.0,
                "hours": int(len(group)),
                "median_net_foreign_mwh": float(flows.median()),
                "import_share": float(np.mean(flows > 0)),
            }
        )
    return pd.DataFrame(rows)


def price_distribution(panel: pd.DataFrame, role: str) -> dict[str, float | int | None]:
    subset = _role(panel, role)
    if subset.empty:
        return {"n": 0, "sample_role": role}
    shape = price_shape(subset["price_eur"].to_numpy(dtype=float))
    shape["sample_role"] = role
    return shape


def price_by_clock(panel: pd.DataFrame, role: str, by: str) -> pd.DataFrame:
    subset = _role(panel, role).dropna(subset=["price_eur"])
    if subset.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for key, group in subset.groupby(by, sort=True):
        shape = price_shape(group["price_eur"].to_numpy(dtype=float))
        rows.append(
            {
                by: key,
                "n": shape.get("n", 0),
                "median": shape.get("median"),
                "mean": shape.get("mean"),
                "share_negative": shape.get("share_negative"),
            }
        )
    return pd.DataFrame(rows)


def negative_episode_table(panel: pd.DataFrame, role: str) -> dict[str, float | int | None]:
    subset = _role(panel, role)
    if subset.empty:
        return {"n_episodes": 0}
    durations = negative_price_episodes(subset["hour_utc"], subset["price_eur"])
    summary = episode_summary(durations)
    summary["sample_role"] = role
    return summary


def series_dependence(panel: pd.DataFrame, role: str, columns: tuple[str, ...]) -> pd.DataFrame:
    subset = _role(panel, role)
    rows: list[dict[str, object]] = []
    if subset.empty:
        return pd.DataFrame()
    for column in columns:
        for item in correlation_at_exact_lags(subset["hour_utc"], subset[column], PHYSICAL_LAGS):
            rows.append({"sample_role": role, "column": column, **item})
        changes = change_summary(exact_hour_changes(subset["hour_utc"], subset[column]))
        rows.append({"sample_role": role, "column": column, "lag_hours": "ramp_1h", **changes})
    return pd.DataFrame(rows)


def cross_dependence(panel: pd.DataFrame, role: str, columns: tuple[str, ...]) -> pd.DataFrame:
    subset = _role(panel, role)
    rows: list[dict[str, object]] = []
    if subset.empty:
        return pd.DataFrame()
    for index, left in enumerate(columns):
        for right in columns[index + 1 :]:
            result = pairwise_correlation(subset[left], subset[right])
            rows.append({"left": left, "right": right, **result})
    return pd.DataFrame(rows)


def variance_by_year(panel: pd.DataFrame, role: str, columns: tuple[str, ...]) -> pd.DataFrame:
    subset = _role(panel, role)
    rows: list[dict[str, object]] = []
    if subset.empty:
        return pd.DataFrame()
    for year, group in subset.groupby("local_year", sort=True):
        for column in columns:
            series = group[column].dropna().to_numpy(dtype=float)
            rows.append(
                {
                    "local_year": int(year),
                    "column": column,
                    "n": int(series.size),
                    "std_mwh": None if series.size == 0 else float(np.std(series, ddof=0)),
                    "p10": None if series.size == 0 else float(np.quantile(series, 0.10)),
                    "p50": None if series.size == 0 else float(np.quantile(series, 0.50)),
                    "p90": None if series.size == 0 else float(np.quantile(series, 0.90)),
                }
            )
    return pd.DataFrame(rows)


def hierarchy_hour_coverage(panel: pd.DataFrame, role: str) -> dict[str, float | int | None]:
    """Share of hours in which every renewable bottom series is observed."""

    subset = _role(panel, role)
    if subset.empty:
        return {"n": 0}
    renewable_bottoms = [
        "offshore_wind_lt_100mw_mwh",
        "offshore_wind_ge_100mw_mwh",
        "onshore_wind_lt_50kw_mwh",
        "onshore_wind_ge_50kw_mwh",
        "solar_power_lt_10kw_mwh",
        "solar_power_ge_10_lt_40kw_mwh",
        "solar_power_ge_40kw_mwh",
    ]
    # The panel stores aggregates. Reconstruct completeness from the aggregates:
    # offshore and onshore and solar size are null if any constituent is null.
    complete = subset[["offshore_mwh", "onshore_mwh", "solar_size_mwh"]].notna().all(axis=1)
    wind = subset[["offshore_mwh", "onshore_mwh"]].notna().all(axis=1)
    return {
        "n": int(len(subset)),
        "wind_hierarchy_hours": int(wind.sum()),
        "wind_hierarchy_share": float(wind.mean()),
        "renewable_hierarchy_hours": int(complete.sum()),
        "renewable_hierarchy_share": float(complete.mean()),
        "note": (
            "Completeness uses the strict sums. A null size class makes the aggregate null. "
            f"Bottoms: {', '.join(renewable_bottoms)}. The top is not total domestic generation."
        ),
    }


def descriptive_panel(panel: pd.DataFrame) -> pd.DataFrame:
    """Settlement hours from local 2020 onward, including 2025 and 2026."""

    if panel.empty:
        return panel
    return panel.loc[panel["sample_role"].isin(("development", "validation", "examined"))].copy()


def field_availability(panel: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    """First and last non-null hour of each field. Null is not a zero."""

    if panel.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for column in columns:
        if column in seen or column not in panel:
            continue
        seen.add(column)
        observed = panel.loc[panel[column].notna()]
        rows.append(
            {
                "column": column,
                "observed_hours": int(len(observed)),
                "null_hours": int(panel[column].isna().sum()),
                "first_observed_utc": None if observed.empty else observed["hour_utc"].min().isoformat(),
                "last_observed_utc": None if observed.empty else observed["hour_utc"].max().isoformat(),
            }
        )
    return pd.DataFrame(rows)


def year_to_date_energy(panel: pd.DataFrame, cutoff: date) -> pd.DataFrame:
    """Observed energy through a common month-day. The sum is not annualised."""

    from dk1_power.research.samples import in_common_ytd, ytd_end_exclusive

    subset = descriptive_panel(panel)
    if subset.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    labels = component_columns()
    for year, group in subset.groupby("local_year", sort=True):
        year_number = int(year)
        local_days = pd.to_datetime(group["local_date"]).dt.date
        window = group.loc[local_days.map(lambda day: in_common_ytd(day, cutoff)).to_numpy()]
        end = ytd_end_exclusive(year_number, cutoff)
        expected = expected_hour_count(date(year_number, 1, 1), end)
        for column in ENERGY_COLUMNS:
            if column not in window:
                continue
            series = window[column]
            finite = series.dropna()
            nulls = int(series.isna().sum())
            window_hours = int(window["hour_utc"].nunique())
            rows.append(
                {
                    "local_year": year_number,
                    "column": column,
                    "label": labels.get(column, column),
                    "cutoff_month_day": f"{cutoff.month:02d}-{cutoff.day:02d}",
                    "energy_mwh": None if finite.empty else float(finite.sum()),
                    "energy_gwh": None if finite.empty else float(finite.sum()) / 1000.0,
                    "observed_hours": int(finite.shape[0]),
                    "null_hours": nulls,
                    "window_hours": window_hours,
                    "expected_hours": expected,
                    "missing_hours": expected - window_hours,
                    "coverage": window_hours / expected if expected else None,
                    "complete_window": window_hours == expected and nulls == 0,
                    "annualised": False,
                    "calendar_label": "common_year_to_date",
                }
            )
    return pd.DataFrame(rows)


def rolling_twelve_month_energy(panel: pd.DataFrame, column: str) -> pd.DataFrame:
    """Trailing twelve local months of observed energy.

    The sum is the energy in observed hours. It is not scaled up when hours
    are missing. ``complete_window`` is true only when every expected hour in
    the twelve months is present and the column has no null.
    """

    subset = descriptive_panel(panel)
    if subset.empty or column not in subset:
        return pd.DataFrame()
    months = (
        subset.loc[:, ["local_year", "local_month"]]
        .drop_duplicates()
        .sort_values(["local_year", "local_month"])
        .itertuples(index=False)
    )
    rows: list[dict[str, object]] = []
    for year, month in months:
        end_year = int(year)
        end_month = int(month)
        start_index = end_year * 12 + (end_month - 1) - 11
        start_year, start_month_index = divmod(start_index, 12)
        start = date(start_year, start_month_index + 1, 1)
        if end_month == 12:
            end = date(end_year + 1, 1, 1)
        else:
            end = date(end_year, end_month + 1, 1)
        local_days = pd.to_datetime(subset["local_date"])
        window = subset.loc[(local_days >= pd.Timestamp(start)) & (local_days < pd.Timestamp(end))]
        expected = expected_hour_count(start, end)
        series = window[column]
        finite = series.dropna()
        observed = int(window["hour_utc"].nunique())
        nulls = int(series.isna().sum())
        rows.append(
            {
                "column": column,
                "window_end_local_year": end_year,
                "window_end_local_month": end_month,
                "window_start": start.isoformat(),
                "window_end_exclusive": end.isoformat(),
                "energy_mwh": None if finite.empty else float(finite.sum()),
                "observed_value_hours": int(finite.shape[0]),
                "null_hours": nulls,
                "observed_hours": observed,
                "expected_hours": expected,
                "coverage": observed / expected if expected else None,
                "complete_window": observed == expected and nulls == 0,
                "annualised": False,
            }
        )
    return pd.DataFrame(rows)


def six_category_composition(panel: pd.DataFrame) -> pd.DataFrame:
    """Shares among six reported categories on hours where all six are observed.

    The denominator excludes hydro, unknown production and self-consumption.
    It is not total domestic generation and it is not the strict renewable share.

    ``mean_hourly_share`` is the mean of the hourly shares. ``energy_share`` is
    the technology's total MWh divided by the six-category total on the same
    hours. Annual composition uses the energy share.
    """

    columns = (
        "offshore_mwh",
        "onshore_mwh",
        "solar_size_mwh",
        "central_power_mwh",
        "local_power_mwh",
        "commercial_power_mwh",
    )
    subset = descriptive_panel(panel)
    if subset.empty:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for year, group in subset.groupby("local_year", sort=True):
        complete = group.dropna(subset=list(columns))
        total = complete.loc[:, list(columns)].sum(axis=1)
        positive = complete.loc[total > 0]
        denominator = positive.loc[:, list(columns)].sum(axis=1)
        energy_total = float(denominator.sum()) if not positive.empty else 0.0
        row: dict[str, object] = {
            "local_year": int(year),
            "hours": int(len(group)),
            "hours_with_all_six": int(len(complete)),
            "hours_with_positive_denominator": int(len(positive)),
            "denominator": "offshore + onshore + solar size classes + central + local + commercial",
            "excludes": "hydro, unknown production, self-consumption, exchanges",
            "annual_composition": "energy_share",
            "not_total_domestic_generation": True,
        }
        for column in columns:
            if positive.empty or energy_total <= 0.0:
                row[f"mean_hourly_share_{column}"] = None
                row[f"energy_share_{column}"] = None
                continue
            row[f"mean_hourly_share_{column}"] = float((positive[column] / denominator).mean())
            row[f"energy_share_{column}"] = float(positive[column].sum() / energy_total)
        rows.append(row)
    return pd.DataFrame(rows)
