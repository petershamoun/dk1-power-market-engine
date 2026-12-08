"""Figures for the seven research chapters.

Drawing uses data that the chapter has already calculated. Light and dark
themes share one drawing function. An empty frame does not write a file.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes

from dk1_power.research.definitions import MIN_BIN_COUNT
from dk1_power.research.panel import component_columns
from dk1_power.research.theme import DARK, LIGHT, TECHNOLOGY_COLORS, Theme, apply_theme, save_figure, themed_paths

PLOT_LAGS = (1, 24, 168)


def _single_number(selected: object, *, label: str) -> object:
    """Return one magnitude. A vector means the category key was not unique."""

    if isinstance(selected, pd.Series | pd.DataFrame) or (isinstance(selected, np.ndarray) and np.ndim(selected) > 0):
        raise ValueError(
            f"{label} matched more than one row. Each bar or point needs one number. "
            "The rows are not averaged, dropped, or filled."
        )
    return selected


def autocorrelation_series(table: pd.DataFrame) -> tuple[list[str], dict[int, list[float]]]:
    """One label per series and one coefficient per plotted lag.

    Sample roles stay separate when the table contains more than one. A missing
    row or a null coefficient becomes NaN. Two coefficients for the same series
    and lag raise, because that collision is not resolved by averaging.
    """

    if table.empty or "lag_hours" not in table.columns or "column" not in table.columns:
        return [], {}
    use = table.loc[table["lag_hours"].isin(PLOT_LAGS)].copy()
    if use.empty:
        return [], {}
    several_roles = "sample_role" in use.columns and use["sample_role"].nunique(dropna=False) > 1
    several_columns = use["column"].nunique(dropna=False) > 1
    if several_roles and several_columns:
        series = use["sample_role"].map(str) + " " + use["column"].map(str)
    elif several_roles:
        series = use["sample_role"].map(str)
    else:
        series = use["column"].map(str)
    use = use.assign(_series=series)
    labels = list(dict.fromkeys(use["_series"]))
    by_lag: dict[int, list[float]] = {}
    for lag in PLOT_LAGS:
        group = use.loc[use["lag_hours"] == lag]
        values: list[float] = []
        for label in labels:
            matched = group.loc[group["_series"] == label, "correlation"]
            if matched.empty:
                values.append(np.nan)
                continue
            if len(matched) != 1:
                raise ValueError(
                    f"{label} has {len(matched)} correlations at lag {lag} h. "
                    "Each bar needs one coefficient. The values are not averaged, dropped, or filled."
                )
            value = matched.iloc[0]
            values.append(np.nan if value is None or pd.isna(value) else float(value))
        by_lag[lag] = values
    return labels, by_lag


def _finish(draw: Callable[[Axes, Theme], bool], path: Path, caption: str, themes: tuple[Theme, ...]) -> bool:
    wrote = False
    for theme, target in themed_paths(path, themes):
        apply_theme(theme)
        fig, ax = plt.subplots(figsize=(8.6, 5.0))
        fig.subplots_adjust(bottom=0.24, left=0.1, right=0.98, top=0.88)
        if not draw(ax, theme):
            plt.close(fig)
            continue
        save_figure(fig, target, theme, caption)
        wrote = True
    return wrote


def coverage_bars(table: pd.DataFrame, path: Path, caption: str) -> bool:
    """Observed and expected hours. A short year stays short. It is not stretched."""

    def draw(ax: Axes, theme: Theme) -> bool:
        if table.empty:
            return False
        years = table["local_year"].astype(int)
        x = np.arange(len(table))
        width = 0.38
        ax.bar(x - width / 2, table["expected_hours"], width=width, color=theme.grid, label="Expected hours")
        ax.bar(x + width / 2, table["observed_hours"], width=width, color="#2f6fad", label="Observed hours")
        ceiling = float(table["expected_hours"].max()) if len(table) else 0.0
        for index, row in enumerate(table.itertuples(index=False)):
            if not row.expected_hours:
                continue
            share = row.observed_hours / row.expected_hours
            label = "100%" if share >= 0.995 else f"{share:.1%}"
            ax.text(
                index,
                row.expected_hours + ceiling * 0.02,
                label,
                ha="center",
                va="bottom",
                fontsize=8,
                color=theme.text,
            )
        ax.set_ylim(0, ceiling * 1.16 if ceiling else 1)
        ax.set_xticks(x, [str(year) for year in years])
        ax.set_ylabel("Hours")
        ax.set_xlabel("Danish local year")
        ax.set_title("Settlement coverage", loc="left")
        ax.legend(loc="center left", bbox_to_anchor=(1.02, 0.5))
        figure = ax.figure
        if figure is not None:
            figure.subplots_adjust(right=0.78)
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT,))


def annual_generation(energy: pd.DataFrame, path: Path, caption: str) -> bool:
    """Complete-year energy. Years without a complete total are gaps in the line."""

    columns = [
        "offshore_mwh",
        "onshore_mwh",
        "solar_size_mwh",
        "central_power_mwh",
        "local_power_mwh",
        "commercial_power_mwh",
    ]
    complete = energy.loc[energy["complete_component_year"] & energy["column"].isin(columns)].copy()

    def draw(ax: Axes, theme: Theme) -> bool:
        if complete.empty:
            return False
        labels = component_columns()
        years = sorted(int(year) for year in complete["local_year"].unique())
        span = list(range(min(years), max(years) + 1))
        for column in columns:
            group = complete.loc[complete["column"] == column].set_index("local_year")
            values = [
                np.nan
                if year not in group.index
                else float(_single_number(group.loc[year, "energy_gwh"], label=f"{column} {year}"))
                for year in span
            ]
            ax.plot(
                span,
                values,
                marker="o",
                linewidth=1.6,
                color=TECHNOLOGY_COLORS[column],
                label=labels.get(column, column),
            )
        ax.set_xlabel("Danish local year")
        ax.set_ylabel("Observed energy (GWh)")
        ax.set_title("Reported generation, complete local years", loc="left")
        ax.legend(ncol=2, loc="upper left")
        ax.grid(axis="y")
        ax.set_xticks(span)
        return True

    return _finish(draw, path, caption, (LIGHT, DARK))


def ytd_generation(table: pd.DataFrame, path: Path, caption: str) -> bool:
    columns = ["offshore_mwh", "onshore_mwh", "solar_size_mwh"]

    def draw(ax: Axes, theme: Theme) -> bool:
        use = table.loc[table["column"].isin(columns)]
        if use.empty:
            return False
        labels = component_columns()
        years = sorted(int(year) for year in use["local_year"].unique())
        x = np.arange(len(years))
        width = 0.24
        for index, column in enumerate(columns):
            group = use.loc[use["column"] == column].set_index("local_year")
            values = [
                np.nan
                if year not in group.index
                else _single_number(group.loc[year, "energy_gwh"], label=f"{column} {year}")
                for year in years
            ]
            ax.bar(
                x + (index - 1) * width,
                values,
                width=width,
                color=TECHNOLOGY_COLORS[column],
                label=labels.get(column, column),
            )
        ax.set_xticks(x, [str(year) for year in years])
        ax.set_ylabel("Observed energy (GWh)")
        ax.set_xlabel("Danish local year, common year-to-date window")
        ax.set_title("Comparable year-to-date generation", loc="left")
        ax.legend()
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT,))


def residual_hexbin(frame: pd.DataFrame, path: Path, caption: str) -> bool:
    def draw(ax: Axes, theme: Theme) -> bool:
        if frame.empty:
            return False
        image = ax.hexbin(
            frame["residual_mwh"],
            frame["price_eur"],
            gridsize=35,
            mincnt=1,
            cmap="YlGnBu",
            linewidths=0,
        )
        ax.axhline(0.0, color=theme.muted, linewidth=0.6)
        ax.set_xlabel("Zone residual demand (MWh)")
        ax.set_ylabel("Day-ahead price (EUR/MWh)")
        ax.set_title("Price and zone residual demand", loc="left")
        fig = ax.figure
        assert fig is not None
        bar = fig.colorbar(image, ax=ax, fraction=0.046, pad=0.04)
        bar.set_label("Hours", color=theme.text)
        bar.ax.yaxis.set_tick_params(color=theme.muted)
        plt.setp(bar.ax.get_yticklabels(), color=theme.muted)
        return True

    return _finish(draw, path, caption, (LIGHT, DARK))


def quantile_curves(table: pd.DataFrame, path: Path, caption: str) -> bool:
    def draw(ax: Axes, theme: Theme) -> bool:
        drawn = table.loc[table["report_quantiles"] == True]  # noqa: E712
        if drawn.empty:
            return False
        centre = (drawn["bin_left_mwh"] + drawn["bin_right_mwh"]) / 2
        ax.fill_between(centre, drawn["p10"], drawn["p90"], color="#2f6fad", alpha=0.18, linewidth=0)
        ax.plot(centre, drawn["p50"], color="#2f6fad", linewidth=1.8, label="Median")
        ax.plot(centre, drawn["p10"], color=theme.muted, linewidth=1.0, label="P10 and P90")
        ax.plot(centre, drawn["p90"], color=theme.muted, linewidth=1.0)
        ax.axhline(0.0, color=theme.spine, linewidth=0.6)
        ax.set_xlabel("Zone residual demand bin centre (MWh)")
        ax.set_ylabel("Day-ahead price (EUR/MWh)")
        ax.set_title(f"Conditional prices, bins with at least {MIN_BIN_COUNT} hours", loc="left")
        ax.legend()
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT, DARK))


def capture_spreads(table: pd.DataFrame, path: Path, caption: str) -> bool:
    colors = {
        "offshore": TECHNOLOGY_COLORS["offshore_mwh"],
        "onshore": TECHNOLOGY_COLORS["onshore_mwh"],
        "solar": TECHNOLOGY_COLORS["solar_size_mwh"],
    }

    def draw(ax: Axes, theme: Theme) -> bool:
        defined = table.loc[table["status"] == "defined"]
        if defined.empty or "local_year" not in defined:
            return False
        for technology, group in defined.groupby("technology", sort=False):
            ordered = group.sort_values("local_year")
            ax.plot(
                ordered["local_year"],
                ordered["capture_spread_eur_mwh"],
                marker="o",
                color=colors.get(str(technology), theme.text),
                label=str(technology),
            )
        ax.axhline(0.0, color=theme.muted, linewidth=0.6)
        ax.set_xlabel("Danish local year")
        ax.set_ylabel("Capture spread (EUR/MWh)")
        ax.set_title("Capture price minus the matched reference price", loc="left")
        ax.legend()
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT,))


def price_duration(curve: pd.DataFrame, path: Path, caption: str) -> bool:
    def draw(ax: Axes, theme: Theme) -> bool:
        if curve.empty:
            return False
        ax.plot(curve["duration_share"] * 100, curve["price_eur_mwh"], color="#2f6fad", linewidth=1.4)
        ax.axhline(0.0, color=theme.muted, linewidth=0.6)
        ax.axhline(150.0, color="#a15a56", linewidth=0.8, linestyle="--")
        ax.set_xlabel("Share of observed delivery intervals (%)")
        ax.set_ylabel("Day-ahead price (EUR/MWh)")
        ax.set_title("Price duration", loc="left")
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT, DARK))


def autocorrelation_bars(table: pd.DataFrame, path: Path, caption: str) -> bool:
    def draw(ax: Axes, theme: Theme) -> bool:
        labels, by_lag = autocorrelation_series(table)
        if not labels:
            return False
        x = np.arange(len(labels))
        width = 0.25
        palette = ["#2f6fad", "#1f8a84", "#e0a100"]
        for index, lag in enumerate(PLOT_LAGS):
            heights = np.asarray(by_lag[lag], dtype=np.float64)
            ax.bar(x + (index - 1) * width, heights, width=width, color=palette[index], label=f"{lag} h")
        ax.axhline(0.0, color=theme.muted, linewidth=0.6)
        ax.set_xticks(x, labels, rotation=20, ha="right")
        plotted = table.loc[table["lag_hours"].isin(PLOT_LAGS)] if "lag_hours" in table.columns else table
        role_axis = (
            "sample_role" in plotted.columns
            and plotted["sample_role"].nunique(dropna=False) > 1
            and plotted["column"].nunique(dropna=False) == 1
        )
        if role_axis:
            ax.set_xlabel("Sample role")
        ax.set_ylabel("Correlation at an exact UTC lag")
        ax.set_title("Persistence", loc="left")
        ax.set_ylim(-0.2, 1.05)
        ax.legend(title="Lag")
        ax.grid(axis="y")
        return True

    return _finish(draw, path, caption, (LIGHT,))


ROLE_COLORS = {
    "development": "#2f6fad",
    "validation": "#1f8a84",
    "examined": "#a15a56",
}


def diurnal_lines(profile: pd.DataFrame) -> list[tuple[str, str, pd.Series]]:
    """One clock-hour series per technology and sample role.

    A technology, role and local hour may contribute one mean. A second row is
    an error. Missing hours stay missing, so the line does not bridge them and
    does not join one sample role to another.
    """

    if profile.empty:
        return []
    required = {"column", "sample_role", "local_hour", "mean_mwh"}
    missing = required.difference(profile.columns)
    if missing:
        raise ValueError(f"diurnal profile is missing {sorted(missing)}")
    counts = profile.groupby(["column", "sample_role", "local_hour"], dropna=False).size()
    if bool((counts != 1).any()):
        raise ValueError(
            "A diurnal profile needs exactly one value for each technology, sample role and local hour. "
            "Rows are not averaged and roles are not connected."
        )
    lines: list[tuple[str, str, pd.Series]] = []
    for column in list(dict.fromkeys(profile["column"])):
        block = profile.loc[profile["column"] == column]
        for role in list(dict.fromkeys(block["sample_role"])):
            rows = block.loc[block["sample_role"] == role]
            hours = rows["local_hour"].astype(int)
            means = pd.to_numeric(rows["mean_mwh"], errors="coerce")
            series = pd.Series(means.to_numpy(dtype=float), index=hours.to_numpy())
            lines.append((str(column), str(role), series.reindex(range(24))))
    return lines


def diurnal_profiles(profile: pd.DataFrame, path: Path, caption: str) -> bool:
    """One panel per technology and one line per sample role."""

    lines = diurnal_lines(profile)
    if not lines:
        return False
    technologies = list(dict.fromkeys(column for column, _role, _series in lines))
    labels = component_columns()
    wrote = False
    for theme, target in themed_paths(path, (LIGHT,)):
        apply_theme(theme)
        fig, axes = plt.subplots(
            len(technologies),
            1,
            figsize=(8.6, 2.2 * len(technologies) + 0.8),
            sharex=True,
            squeeze=False,
        )
        fig.subplots_adjust(bottom=0.16, left=0.12, right=0.98, top=0.94, hspace=0.35)
        drawn = axes.ravel()
        for axis, technology in zip(drawn, technologies, strict=True):
            for column, role, series in lines:
                if column != technology:
                    continue
                axis.plot(
                    series.index.to_numpy(),
                    series.to_numpy(dtype=float),
                    color=ROLE_COLORS.get(role, theme.text),
                    label=role,
                )
            axis.set_title(labels.get(technology, technology), loc="left")
            axis.set_ylabel("MWh")
            axis.grid(axis="y")
        drawn[0].legend(title="Sample role", ncol=3, loc="upper right")
        drawn[-1].set_xlabel("Hour, Europe/Copenhagen")
        drawn[-1].set_xticks(range(0, 24, 2))
        save_figure(fig, target, theme, caption)
        wrote = True
    return wrote
