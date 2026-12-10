"""Common-sample hyperparameter selection for 2024.

A candidate is not ranked on the private subset of hours it chose to forecast.
Hours that no candidate forecasts are a shared gap and are reported separately.
A candidate that misses any remaining hour is ineligible. Coverage is reported
for every candidate and is not added to the selection loss.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from dk1_power.forecasting.evaluate import point_metrics


@dataclass(frozen=True)
class ForecastCandidate:
    """One hyperparameter candidate and the forecasts it issued."""

    key: str
    predictions: pd.DataFrame
    tie_break: tuple[float, ...] = ()


def choose_on_common_sample(
    candidates: Sequence[ForecastCandidate],
    eligible_delivery_time_utc: pd.Series,
    *,
    selection_start: date,
    selection_end: date,
) -> dict[str, object]:
    """Choose the candidate with the lowest MAE on the shared 2024 hours.

    ``eligible_delivery_time_utc`` is the population: 2024 hours with a finite
    target and a complete restricted design. DST-incomplete hours stay out of
    this population and are counted in the DST coverage report.
    """

    if not candidates:
        raise ValueError("hyperparameter selection received no candidates")
    population = _unique_times(eligible_delivery_time_utc)
    if population.size == 0:
        raise ValueError(
            "hyperparameter selection has no eligible hours in "
            f"{selection_start.isoformat()} through {selection_end.isoformat()}."
        )
    issued = {candidate.key: _finite_points(candidate.predictions, population) for candidate in candidates}
    shared_gap = [stamp for stamp in population if all(stamp not in points for points in issued.values())]
    scoring = np.array([stamp for stamp in population if stamp not in set(shared_gap)], dtype=np.int64)
    if scoring.size == 0:
        raise ValueError("hyperparameter selection has no hour that any candidate forecast")
    rows: list[dict[str, object]] = []
    eligible_keys: list[str] = []
    for candidate in candidates:
        points = issued[candidate.key]
        finite_keys = [stamp for stamp in population if stamp in points]
        coverage_n = len(finite_keys)
        complete = all(stamp in points for stamp in scoring)
        common_points = [points[stamp] for stamp in scoring if stamp in points]
        common_actual = _targets_for(candidate.predictions, [stamp for stamp in scoring if stamp in points])
        if complete:
            metrics = point_metrics(pd.Series(common_actual), pd.Series(common_points))
            eligible_keys.append(candidate.key)
        else:
            metrics = {"n": 0, "mae": None}
        own_actual, own_point = _own_sample(candidate.predictions, population)
        own = point_metrics(pd.Series(own_actual), pd.Series(own_point))
        rows.append(
            {
                "key": candidate.key,
                "coverage_n": coverage_n,
                "eligible_n": int(population.size),
                "coverage_share": float(coverage_n / population.size),
                "eligible_for_selection": complete,
                "common_n": int(metrics["n"]),
                "mae": metrics["mae"],
                "own_sample_n": own["n"],
                "own_sample_mae": own["mae"],
                "tie_break": list(candidate.tie_break),
            }
        )
    ranked = [row for row in rows if row["eligible_for_selection"] and row["mae"] is not None]
    if not ranked:
        summary = ", ".join(f"{row['key']} covers {row['coverage_n']}/{row['eligible_n']}" for row in rows)
        raise ValueError(f"no candidate covers the common 2024 hours ({summary})")
    winner = min(ranked, key=lambda row: (float(row["mae"]), *row["tie_break"]))
    return {
        "chosen_key": winner["key"],
        "criterion": "mae_on_hours_every_eligible_candidate_forecast",
        "selection_start": selection_start.isoformat(),
        "selection_end_exclusive": selection_end.isoformat(),
        "eligible_n": int(population.size),
        "shared_unforecast_n": len(shared_gap),
        "common_n": int(winner["common_n"]),
        "candidates": rows,
        "own_sample_mae_used_for_selection": False,
    }


def eligible_delivery_times(
    frame: pd.DataFrame,
    columns: Sequence[str],
    *,
    selection_start: date,
    selection_end: date,
) -> pd.Series:
    """2024 delivery timestamps with a finite target and a complete design."""

    if frame.empty:
        return pd.Series(dtype="datetime64[ns, UTC]")
    local = pd.to_datetime(frame["delivery_local_date"]).dt.date
    window = (local >= selection_start) & (local < selection_end)
    target = pd.to_numeric(frame["target_price_eur"], errors="coerce")
    design = frame.loc[:, list(columns)].apply(pd.to_numeric, errors="coerce")
    complete = np.isfinite(design.to_numpy(dtype=float)).all(axis=1)
    mask = window.to_numpy() & target.notna().to_numpy() & np.isfinite(target.to_numpy(dtype=float)) & complete
    return pd.to_datetime(frame.loc[mask, "delivery_time_utc"], utc=True)


def _unique_times(values: pd.Series) -> np.ndarray:
    stamps = pd.to_datetime(values, utc=True).astype("int64").to_numpy()
    unique = np.unique(stamps)
    return unique[unique > np.iinfo(np.int64).min]


def _finite_points(predictions: pd.DataFrame, population: np.ndarray) -> dict[int, float]:
    if predictions.empty:
        return {}
    stamps = pd.to_datetime(predictions["delivery_time_utc"], utc=True).astype("int64").to_numpy()
    points = pd.to_numeric(predictions["point"], errors="coerce").to_numpy(dtype=float)
    allowed = set(population.tolist())
    issued: dict[int, float] = {}
    for stamp, point in zip(stamps, points, strict=True):
        if stamp not in allowed or not np.isfinite(point):
            continue
        if stamp in issued:
            raise ValueError("a candidate issued more than one forecast for one delivery timestamp")
        issued[int(stamp)] = float(point)
    return issued


def _targets_for(predictions: pd.DataFrame, stamps: list[int]) -> list[float]:
    if not stamps:
        return []
    keys = pd.to_datetime(predictions["delivery_time_utc"], utc=True).astype("int64")
    target = pd.to_numeric(predictions["target_price_eur"], errors="coerce")
    lookup = dict(zip(keys.tolist(), target.tolist(), strict=True))
    return [float(lookup[stamp]) for stamp in stamps]


def _own_sample(predictions: pd.DataFrame, population: np.ndarray) -> tuple[list[float], list[float]]:
    if predictions.empty:
        return [], []
    stamps = pd.to_datetime(predictions["delivery_time_utc"], utc=True).astype("int64").to_numpy()
    target = pd.to_numeric(predictions["target_price_eur"], errors="coerce").to_numpy(dtype=float)
    point = pd.to_numeric(predictions["point"], errors="coerce").to_numpy(dtype=float)
    allowed = set(population.tolist())
    actuals: list[float] = []
    forecasts: list[float] = []
    for stamp, actual, forecast in zip(stamps, target, point, strict=True):
        if stamp in allowed and np.isfinite(actual) and np.isfinite(forecast):
            actuals.append(float(actual))
            forecasts.append(float(forecast))
    return actuals, forecasts
