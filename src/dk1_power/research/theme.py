"""Shared Matplotlib theme for the research figures.

Light figures are the publication set. Dark figures use the same geometry and
the same series. Technology colours stay recognisable on both backgrounds.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402


@dataclass(frozen=True)
class Theme:
    name: str
    face: str
    text: str
    muted: str
    grid: str
    spine: str
    suffix: str


LIGHT = Theme(
    name="light",
    face="#fbfbfa",
    text="#1c1c1c",
    muted="#5c6570",
    grid="#e4e2dc",
    spine="#c8c6c0",
    suffix="",
)
DARK = Theme(
    name="dark",
    face="#16181d",
    text="#f4f1ea",
    muted="#b7b1a6",
    grid="#2c313a",
    spine="#3a404a",
    suffix="_dark",
)

# Offshore blue, onshore teal, solar amber, central muted red,
# local muted violet, commercial slate.
TECHNOLOGY_COLORS = {
    "offshore_mwh": "#2f6fad",
    "onshore_mwh": "#1f8a84",
    "solar_size_mwh": "#e0a100",
    "central_power_mwh": "#a15a56",
    "local_power_mwh": "#7e6b90",
    "commercial_power_mwh": "#5e6a73",
    "hydro_power_mwh": "#8d6e63",
    "unknown_prod_mwh": "#9aa0a6",
    "gross_consumption_mwh": "#3d4c5c",
    "wind_mwh": "#2f6fad",
}


def apply_theme(theme: Theme) -> None:
    """Set rcParams for one figure. Call again before a figure in the other theme."""

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.titlesize": 13,
            "axes.titleweight": "regular",
            "axes.labelsize": 10,
            "axes.facecolor": theme.face,
            "axes.edgecolor": theme.spine,
            "axes.labelcolor": theme.text,
            "axes.titlecolor": theme.text,
            "xtick.color": theme.muted,
            "ytick.color": theme.muted,
            "text.color": theme.text,
            "figure.facecolor": theme.face,
            "savefig.facecolor": theme.face,
            "grid.color": theme.grid,
            "grid.linewidth": 0.6,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "legend.frameon": False,
            "legend.fontsize": 8,
        }
    )


def save_figure(fig: plt.Figure, path: Path, theme: Theme, caption: str) -> None:
    """Write one figure with the caption outside the axes."""

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.text(0.01, 0.012, caption, fontsize=8, color=theme.muted, ha="left", va="bottom", wrap=True)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def themed_paths(path: Path, themes: tuple[Theme, ...]) -> list[tuple[Theme, Path]]:
    """Light keeps the requested name. Dark adds a suffix before the extension."""

    pairs: list[tuple[Theme, Path]] = []
    for theme in themes:
        if theme.suffix:
            pairs.append((theme, path.with_name(f"{path.stem}{theme.suffix}{path.suffix}")))
        else:
            pairs.append((theme, path))
    return pairs
