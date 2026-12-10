"""Research figures for the ex-post tables.

A figure states its sample in the subtitle the caller supplies. This module
does not read a database and does not invent a DK1 result.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from cross_market.topology import DK1_ZONE
from market_data.plan import NEIGHBOUR_ZONES

ZONE_ORDER = (DK1_ZONE, *NEIGHBOUR_ZONES)
COLORS = ("#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00")


def write_figures(
    tables: dict[str, pd.DataFrame],
    directory: Path,
    *,
    source_note: str,
) -> list[Path]:
    """Write the standard figures. Returns the paths that were created."""

    directory.mkdir(parents=True, exist_ok=True)
    written = [
        _correlation_heatmap(tables["correlation_overall"], directory / "correlation_heatmap.png", source_note),
        _spread_bars(tables["spreads"], directory / "absolute_spreads.png", source_note),
        _negative_bars(tables["negative_cooccurrence"], directory / "negative_cooccurrence.png", source_note),
        _lead_lag(tables["lead_lag"], directory / "lead_lag.png", source_note),
    ]
    return [path for path in written if path is not None]


def _correlation_heatmap(table: pd.DataFrame, path: Path, source_note: str) -> Path | None:
    if table.empty:
        return None
    matrix = pd.DataFrame(np.nan, index=ZONE_ORDER, columns=ZONE_ORDER, dtype=float)
    for _, row in table.iterrows():
        matrix.loc[row["left_zone"], row["right_zone"]] = row["correlation"]
        matrix.loc[row["right_zone"], row["left_zone"]] = row["correlation"]
    fig, ax = plt.subplots(figsize=(8.2, 6.4))
    image = ax.imshow(matrix.to_numpy(dtype=float), vmin=-1, vmax=1, cmap="coolwarm")
    ax.set_xticks(range(len(ZONE_ORDER)), list(ZONE_ORDER))
    ax.set_yticks(range(len(ZONE_ORDER)), list(ZONE_ORDER))
    ax.set_title("Ex-post hourly price correlation")
    for row_index, left in enumerate(ZONE_ORDER):
        for column_index, right in enumerate(ZONE_ORDER):
            value = matrix.loc[left, right]
            if pd.notna(value):
                ax.text(column_index, row_index, f"{value:.2f}", ha="center", va="center", fontsize=8)
    fig.colorbar(image, ax=ax, fraction=0.046, pad=0.04).set_label("Pearson correlation")
    _finish(fig, ax, path, source_note, ylabel="")
    return path


def _spread_bars(table: pd.DataFrame, path: Path, source_note: str) -> Path | None:
    if table.empty or table["mean_absolute_eur_mwh"].isna().all():
        return None
    fig, ax = plt.subplots(figsize=(8.2, 4.8))
    ax.bar(table["price_area"], table["mean_absolute_eur_mwh"], color="#0072B2")
    ax.set_ylabel("Mean absolute spread, EUR/MWh")
    ax.set_title("Neighbour price minus DK1, absolute value")
    _finish(fig, ax, path, source_note, ylabel="Mean absolute spread, EUR/MWh")
    return path


def _negative_bars(table: pd.DataFrame, path: Path, source_note: str) -> Path | None:
    if table.empty or table["share_both_negative"].isna().all():
        return None
    fig, ax = plt.subplots(figsize=(8.6, 4.8))
    positions = np.arange(len(table))
    width = 0.25
    ax.bar(positions - width, table["share_both_negative"], width=width, label="Both negative", color=COLORS[0])
    ax.bar(positions, table["share_only_dk1_negative"], width=width, label="Only DK1", color=COLORS[1])
    ax.bar(
        positions + width,
        table["share_only_neighbour_negative"],
        width=width,
        label="Only neighbour",
        color=COLORS[2],
    )
    ax.set_xticks(positions, list(table["price_area"]))
    ax.set_ylim(0, 1)
    ax.set_ylabel("Share of pairwise-complete hours")
    ax.set_title("Negative-price co-occurrence")
    ax.legend(frameon=False)
    _finish(fig, ax, path, source_note, ylabel="Share of pairwise-complete hours")
    return path


def _lead_lag(table: pd.DataFrame, path: Path, source_note: str) -> Path | None:
    if table.empty:
        return None
    fig, ax = plt.subplots(figsize=(8.6, 4.8))
    for zone, color in zip(NEIGHBOUR_ZONES, COLORS, strict=True):
        subset = table.loc[table["price_area"] == zone]
        ax.plot(subset["lag_hours"], subset["correlation"], label=zone, color=color, linewidth=1.4)
    ax.axhline(0, color="#666666", linewidth=0.6)
    ax.axvline(0, color="#666666", linewidth=0.6)
    ax.set_xlabel("Lag hours in corr(DK1(t), zone(t+lag))")
    ax.set_ylabel("Pearson correlation")
    ax.set_title("Lead–lag association, not a causal lead")
    ax.legend(frameon=False, ncol=5)
    _finish(fig, ax, path, source_note, ylabel="Pearson correlation")
    return path


def _finish(fig: plt.Figure, ax: plt.Axes, path: Path, source_note: str, *, ylabel: str) -> None:
    if ylabel:
        ax.set_ylabel(ylabel)
    fig.text(0.01, 0.01, source_note, fontsize=7, ha="left", va="bottom", wrap=True)
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fig.savefig(path, dpi=150)
    plt.close(fig)
