"""Scores for physical point forecasts.

Comparisons use the hours on which every compared model has a finite point
and the settlement target is finite. Bias is actual minus forecast. A
normalised error is omitted when the mean absolute target is below 1 MWh,
so a near-zero solar night does not produce an unbounded ratio. These rungs
do not issue prediction intervals, so interval coverage is not reported.
Forecast coverage is the share of rows with a finite point.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from dk1_power.forecasting.evaluate import finite_mask, point_metrics

NORMALISED_FLOOR_MWH = 1.0


def volume_metrics(actual: pd.Series, forecast: pd.Series) -> dict[str, float | int | None]:
    """MAE, RMSE, bias and normalised errors. Bias is actual minus forecast."""

    base = point_metrics(actual, forecast)
    metrics: dict[str, float | int | None] = {
        "n": base["n"],
        "mae": base["mae"],
        "rmse": base["rmse"],
        "bias_mwh": base["mean_error"],
        "nmae": None,
        "nrmse": None,
    }
    if not metrics["n"]:
        return metrics
    mask = finite_mask(actual, forecast)
    scale = float(np.mean(np.abs(actual.loc[mask].to_numpy(dtype=float))))
    if scale < NORMALISED_FLOOR_MWH or metrics["mae"] is None or metrics["rmse"] is None:
        return metrics
    metrics["nmae"] = float(metrics["mae"]) / scale
    metrics["nrmse"] = float(metrics["rmse"]) / scale
    return metrics


def evaluation_table(predictions: pd.DataFrame, model_ids: tuple[str, ...]) -> pd.DataFrame:
    """Own-sample and common-sample scores, including season and delivery hour."""

    if predictions.empty or not model_ids:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for series_id, series in predictions.groupby("series_id", sort=False):
        present = tuple(model_id for model_id in model_ids if (series["model_id"] == model_id).any())
        if not present:
            continue
        common = _common_keys(series, present)
        for model_id in present:
            subset = series.loc[series["model_id"] == model_id]
            rows.extend(_slices(subset, series_id=str(series_id), model_id=model_id, sample="own", common=None))
            if common:
                rows.extend(
                    _slices(subset, series_id=str(series_id), model_id=model_id, sample="common", common=common)
                )
    return pd.DataFrame(rows)


def forecast_coverage(predictions: pd.DataFrame) -> list[dict[str, object]]:
    """Share of issued rows with a finite point, by series, model and period."""

    if predictions.empty:
        return []
    rows: list[dict[str, object]] = []
    grouped = predictions.groupby(["series_id", "model_id", "period"], sort=False)
    for key, group in grouped:
        point = pd.to_numeric(group["point_mwh"], errors="coerce")
        finite = int(np.isfinite(point.to_numpy(dtype=float)).sum())
        rows.append(
            {
                "series_id": key[0],
                "model_id": key[1],
                "period": key[2],
                "rows": int(len(group)),
                "finite_points": finite,
                "forecast_coverage": finite / len(group) if len(group) else None,
            }
        )
    return rows


def _slices(
    subset: pd.DataFrame,
    *,
    series_id: str,
    model_id: str,
    sample: str,
    common: set[tuple[str, str]] | None,
) -> list[dict[str, object]]:
    frame = subset if common is None else _filter_common(subset, common)
    rows = [_row(frame, series_id=series_id, model_id=model_id, sample=sample, slice_name="all", slice_value="all")]
    if frame.empty:
        return rows
    for season, group in frame.groupby("season", sort=False):
        rows.append(
            _row(
                group,
                series_id=series_id,
                model_id=model_id,
                sample=sample,
                slice_name="season",
                slice_value=str(season),
            )
        )
    for hour, group in frame.groupby("local_hour", sort=True):
        rows.append(
            _row(
                group,
                series_id=series_id,
                model_id=model_id,
                sample=sample,
                slice_name="local_hour",
                slice_value=str(int(hour)),
            )
        )
    return rows


def _row(
    frame: pd.DataFrame,
    *,
    series_id: str,
    model_id: str,
    sample: str,
    slice_name: str,
    slice_value: str,
) -> dict[str, object]:
    metrics = (
        volume_metrics(frame["target_mwh"], frame["point_mwh"])
        if not frame.empty
        else volume_metrics(pd.Series(dtype=float), pd.Series(dtype=float))
    )
    return {
        "series_id": series_id,
        "model_id": model_id,
        "sample": sample,
        "slice": slice_name,
        "slice_value": slice_value,
        **metrics,
    }


def _common_keys(series: pd.DataFrame, model_ids: tuple[str, ...]) -> set[tuple[str, str]]:
    shared: set[tuple[str, str]] | None = None
    for model_id in model_ids:
        subset = series.loc[series["model_id"] == model_id]
        mask = finite_mask(subset["target_mwh"], subset["point_mwh"])
        keys = {
            (_stamp(origin), _stamp(delivery))
            for origin, delivery in zip(
                subset.loc[mask, "origin_at_utc"],
                subset.loc[mask, "delivery_time_utc"],
                strict=True,
            )
        }
        shared = keys if shared is None else shared & keys
    return shared or set()


def _filter_common(subset: pd.DataFrame, common: set[tuple[str, str]]) -> pd.DataFrame:
    keys = list(
        zip(
            subset["origin_at_utc"].map(_stamp),
            subset["delivery_time_utc"].map(_stamp),
            strict=True,
        )
    )
    keep = [key in common for key in keys]
    return subset.loc[keep]


def _stamp(value: object) -> str:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC").isoformat()
