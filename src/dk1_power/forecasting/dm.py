"""Daily loss aggregates and Diebold-Mariano comparisons.

Hourly price errors are serially dependent inside the day. The comparison
used here first averages absolute error over the local delivery day, on the
hours where both models have a finite forecast and a finite target. The
Diebold-Mariano statistic is then computed on that daily series.

Serial dependence across days is handled by a Newey-West variance with a
Bartlett kernel. The kernel is measured in calendar days, so a missing
delivery day widens the gap instead of being treated as the next observation.
The primary lag is seven calendar days. Lags 0, 14 and 28 are reported as
sensitivity checks and are not used to choose a model.

The unadjusted statistic uses the standard normal reference of Diebold and
Mariano (1995). The primary p-value compares the Harvey, Leybourne and Newbold
(1997) small-sample statistic, with a one-day horizon, to a Student-t
distribution on n−1 degrees of freedom. The horizon is one day because the
series has already been aggregated to days. Primary tests use 2025, 2026, and
2025–2026 only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime

import numpy as np
import pandas as pd
from scipy.stats import t as student_t

DM_HAC_LAG = 7
DM_HORIZON_DAYS = 1
DM_SENSITIVITY_LAGS: tuple[int, ...] = (0, 7, 14, 28)
DM_LIMITATIONS = (
    "Primary p-values compare the Harvey-Leybourne-Newbold statistic with a "
    "Student-t distribution on n-1 degrees of freedom. The unadjusted "
    "Diebold-Mariano statistic is reported against a standard normal reference. "
    "The Bartlett kernel uses calendar distance, so missing days are gaps. "
    "The primary lag is 7 calendar days; lags 0, 14 and 28 are sensitivity checks "
    "and are not used to select a model. Daily aggregation removes the test's view "
    "of dependence inside the delivery day. Heavy tails and the number of pairwise "
    "comparisons are not adjusted for. Years 2020-2024 are outside these tests."
)


def paired_daily_mae(predictions: pd.DataFrame, model_a: str, model_b: str) -> pd.DataFrame:
    """Mean absolute error by local day on the intersection of the two models."""

    left = _finite_errors(predictions, model_a)
    right = _finite_errors(predictions, model_b)
    if left.empty or right.empty:
        return pd.DataFrame(columns=["delivery_local_date", "mae_a", "mae_b", "n_hours"])
    merged = left.merge(right, on="delivery_time_utc", suffixes=("_a", "_b"))
    if merged.empty:
        return pd.DataFrame(columns=["delivery_local_date", "mae_a", "mae_b", "n_hours"])
    rows: list[dict[str, object]] = []
    for local_day, group in merged.groupby("delivery_local_date_a", sort=True):
        rows.append(
            {
                "delivery_local_date": _as_date(local_day),
                "mae_a": float(np.mean(np.abs(group["error_a"].to_numpy(dtype=float)))),
                "mae_b": float(np.mean(np.abs(group["error_b"].to_numpy(dtype=float)))),
                "n_hours": int(len(group)),
            }
        )
    return pd.DataFrame(rows)


def diebold_mariano(
    loss_a: np.ndarray,
    loss_b: np.ndarray,
    *,
    hac_lag: int = DM_HAC_LAG,
    horizon: int = DM_HORIZON_DAYS,
    dates: Sequence[date] | None = None,
) -> dict[str, float | int | None]:
    """Two-sided DM test of daily loss A minus daily loss B.

    A negative statistic means A has the smaller loss. When ``dates`` is
    omitted the series is treated as one observation per consecutive day.
    """

    if hac_lag < 0:
        raise ValueError("hac_lag must be non-negative")
    if horizon < 1:
        raise ValueError("horizon must be a positive number of days")
    difference = np.asarray(loss_a, dtype=float) - np.asarray(loss_b, dtype=float)
    if difference.ndim != 1 or np.any(~np.isfinite(difference)):
        raise ValueError("losses must be a finite one-dimensional series")
    ordinals = _ordinals(dates, int(difference.size))
    count = int(difference.size)
    gaps = _calendar_gaps(ordinals)
    if count < 3:
        return _empty_dm(count, hac_lag, gaps)
    mean = float(np.mean(difference))
    variance = _calendar_bartlett_variance(difference - mean, ordinals, hac_lag)
    if variance <= 1e-18:
        statistic = 0.0 if abs(mean) <= 1e-12 else math.copysign(math.inf, mean)
        p_value = 1.0 if statistic == 0.0 else 0.0
        normal_p = p_value
        adjusted = statistic
    else:
        statistic = mean / math.sqrt(variance / count)
        factor = (count + 1 - 2 * horizon + horizon * (horizon - 1) / count) / count
        adjusted = statistic * math.sqrt(factor) if factor > 0.0 else statistic
        p_value = _student_t_two_sided(adjusted, count - 1)
        normal_p = math.erfc(abs(statistic) / math.sqrt(2.0))
    return {
        "n_days": count,
        "n_calendar_gaps": gaps,
        "mean_loss_differential": mean,
        "dm": None if math.isinf(statistic) else float(statistic),
        "dm_hln": None if math.isinf(adjusted) else float(adjusted),
        "p_value": float(p_value),
        "p_value_normal": float(normal_p),
        "hac_lag": hac_lag,
        "horizon_days": horizon,
        "reference_distribution": "student_t",
        "reference_df": count - 1,
        "small_sample_adjustment": "harvey_leybourne_newbold_1997",
    }


def retrospective_dm_tests(
    predictions: pd.DataFrame,
    pairs: Sequence[tuple[str, str]],
    *,
    windows: Sequence[tuple[str, date, date, str]],
    lags: Sequence[int] = DM_SENSITIVITY_LAGS,
) -> pd.DataFrame:
    """DM tests on retrospective windows. Selection years are not in ``windows``."""

    rows: list[dict[str, object]] = []
    for challenger, benchmark in pairs:
        daily = paired_daily_mae(predictions, challenger, benchmark)
        for window_id, start, end, role in windows:
            subset = _window(daily, start, end)
            for lag in lags:
                result = (
                    diebold_mariano(
                        subset["mae_a"].to_numpy(dtype=float),
                        subset["mae_b"].to_numpy(dtype=float),
                        hac_lag=int(lag),
                        dates=subset["delivery_local_date"].tolist(),
                    )
                    if not subset.empty
                    else _empty_dm(0, int(lag), 0)
                )
                rows.append(
                    {
                        "model_id": challenger,
                        "benchmark": benchmark,
                        "evaluation_window": window_id,
                        "evaluation_role": role,
                        "primary_hac": int(lag) == DM_HAC_LAG,
                        "used_for_selection": False,
                        **result,
                    }
                )
    return pd.DataFrame(rows)


def _finite_errors(predictions: pd.DataFrame, model_id: str) -> pd.DataFrame:
    columns = ["delivery_time_utc", "delivery_local_date", "target_price_eur", "point"]
    subset = predictions.loc[predictions["model_id"] == model_id, columns].copy()
    target = pd.to_numeric(subset["target_price_eur"], errors="coerce")
    point = pd.to_numeric(subset["point"], errors="coerce")
    error = target - point
    keep = target.notna() & point.notna() & np.isfinite(target) & np.isfinite(point)
    kept = subset.loc[keep, ["delivery_time_utc", "delivery_local_date"]].copy()
    kept["error"] = error.loc[keep].to_numpy(dtype=float)
    return kept


def _calendar_bartlett_variance(centered: np.ndarray, ordinals: np.ndarray, lag: int) -> float:
    """Bartlett long-run variance. Distance is calendar days, and the form is PSD."""

    count = int(centered.size)
    gaps = np.abs(ordinals.astype(np.int64)[:, None] - ordinals.astype(np.int64)[None, :])
    bandwidth = float(lag + 1)
    weights = np.maximum(0.0, 1.0 - gaps / bandwidth)
    return float(centered @ weights @ centered / count)


def _ordinals(dates: Sequence[date] | None, count: int) -> np.ndarray:
    if dates is None:
        return np.arange(count, dtype=np.int64)
    if len(dates) != count:
        raise ValueError("dates must have one entry per loss")
    ordinals = np.array([_as_date(value).toordinal() for value in dates], dtype=np.int64)
    if np.unique(ordinals).size != count:
        raise ValueError("Diebold-Mariano dates must be unique")
    return ordinals


def _calendar_gaps(ordinals: np.ndarray) -> int:
    if ordinals.size < 2:
        return 0
    ordered = np.sort(ordinals)
    return int(ordered[-1] - ordered[0] + 1 - ordered.size)


def _window(daily: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    if daily.empty:
        return daily
    local = pd.to_datetime(daily["delivery_local_date"]).dt.date
    return daily.loc[(local >= start) & (local < end)].reset_index(drop=True)


def _student_t_two_sided(statistic: float, degrees: int) -> float:
    if degrees < 1 or math.isinf(statistic):
        return 0.0 if math.isinf(statistic) else 1.0
    return float(student_t.sf(abs(statistic), degrees) * 2.0)


def _empty_dm(count: int, hac_lag: int, gaps: int = 0) -> dict[str, float | int | None]:
    return {
        "n_days": count,
        "n_calendar_gaps": gaps,
        "mean_loss_differential": None,
        "dm": None,
        "dm_hln": None,
        "p_value": None,
        "p_value_normal": None,
        "hac_lag": hac_lag,
        "horizon_days": DM_HORIZON_DAYS,
        "reference_distribution": "student_t",
        "reference_df": None if count < 2 else count - 1,
        "small_sample_adjustment": "harvey_leybourne_newbold_1997",
    }


def _as_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.Timestamp(value).date()
