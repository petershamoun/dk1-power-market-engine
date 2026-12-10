"""One regional price factor, fit on the specification window only.

The six lag-24 prices are standardised with the training mean and population
standard deviation, then reduced by a singular-value decomposition. 2024,
2025 and 2026 delivery dates do not enter the loadings.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from cross_market.catalog import level_name
from dk1_power.forecasting.periods import SELECTION_START, SPECIFICATION_START
from market_data.plan import NEIGHBOUR_ZONES

FACTOR_ZONES: tuple[str, ...] = ("DK1", *NEIGHBOUR_ZONES)
MIN_FACTOR_ROWS = 48
AUDIT_DK1_LAG24 = "audit_dk1_lag24h"


@dataclass
class RegionalFactor:
    """Training location, scale and the first principal-component loading."""

    status: str
    training_start: date
    training_end_exclusive: date
    training_rows: int
    zones: tuple[str, ...]
    mean_eur_mwh: tuple[float, ...] | None = None
    std_eur_mwh: tuple[float, ...] | None = None
    loadings: tuple[float, ...] | None = None

    def score(self, values: list[float] | None) -> float | None:
        if self.status != "fit" or values is None or self.mean_eur_mwh is None or self.std_eur_mwh is None:
            return None
        if self.loadings is None or any(value is None or not math.isfinite(value) for value in values):
            return None
        centered = [
            (value - mean) / scale
            for value, mean, scale in zip(values, self.mean_eur_mwh, self.std_eur_mwh, strict=True)
        ]
        return float(sum(item * weight for item, weight in zip(centered, self.loadings, strict=True)))

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "training_start": self.training_start.isoformat(),
            "training_end_exclusive": self.training_end_exclusive.isoformat(),
            "training_rows": self.training_rows,
            "zones": list(self.zones),
            "mean_eur_mwh": None if self.mean_eur_mwh is None else list(self.mean_eur_mwh),
            "std_eur_mwh": None if self.std_eur_mwh is None else list(self.std_eur_mwh),
            "loadings": None if self.loadings is None else list(self.loadings),
            "sign_convention": "The DK1 loading is non-negative.",
            "standardisation": (
                "Training mean and population standard deviation. Applied unchanged outside the fit window."
            ),
            "excluded_delivery_dates": "On or after training_end_exclusive, and before training_start.",
        }


def factor_input_columns() -> tuple[str, ...]:
    return (AUDIT_DK1_LAG24, *(level_name(zone, "lag24h") for zone in NEIGHBOUR_ZONES))


def fit_regional_factor(
    frame: pd.DataFrame,
    *,
    training_end: date = SELECTION_START,
) -> RegionalFactor:
    """Fit on delivery dates in [2020-01-01, training_end).

    ``training_end`` cannot pass 1 January 2024. That keeps 2024 for the
    forecasting package's hyperparameter selection and keeps 2025 and 2026
    out of the loadings.
    """

    if training_end > SELECTION_START:
        raise ValueError(
            "Factor loadings stop before 2024. 2024 is reserved for hyperparameter selection. "
            "2025 and 2026 are not used to estimate scale or loadings."
        )
    if training_end <= SPECIFICATION_START:
        raise ValueError("the factor training window is empty")
    columns = factor_input_columns()
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"cannot fit the factor without {missing}")
    dates = pd.to_datetime(frame["delivery_local_date"]).dt.date
    training = frame.loc[(dates >= SPECIFICATION_START) & (dates < training_end), list(columns)]
    matrix = training.to_numpy(dtype=float)
    finite = np.isfinite(matrix).all(axis=1) if len(matrix) else np.array([], dtype=bool)
    usable = matrix[finite] if len(matrix) else matrix
    base = RegionalFactor(
        status="not_fit",
        training_start=SPECIFICATION_START,
        training_end_exclusive=training_end,
        training_rows=int(usable.shape[0]),
        zones=FACTOR_ZONES,
    )
    if usable.shape[0] < MIN_FACTOR_ROWS:
        base.status = "insufficient_history"
        return base
    mean = usable.mean(axis=0)
    scale = usable.std(axis=0, ddof=0)
    if np.any(scale == 0):
        base.status = "constant_training_column"
        return base
    scaled = (usable - mean) / scale
    _u, _s, vt = np.linalg.svd(scaled, full_matrices=False)
    loading = vt[0].copy()
    if loading[0] < 0:
        loading *= -1.0
    base.status = "fit"
    base.mean_eur_mwh = tuple(float(item) for item in mean)
    base.std_eur_mwh = tuple(float(item) for item in scale)
    base.loadings = tuple(float(item) for item in loading)
    return base
