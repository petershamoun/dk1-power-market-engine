"""Scores for point forecasts and for genuine quantile forecasts.

Comparisons use the intersection of hours on which every compared model issued
a finite point forecast and the target price is finite. Pinball loss, interval
coverage, interval width, and quantile crossing are reported only for models
that issued quantiles. No negative-price probability is computed.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

SLICE_COLUMNS = ("local_year", "season", "horizon_hours", "market_resolution", "period")


def finite_mask(*columns: pd.Series) -> pd.Series:
    mask = pd.Series(True, index=columns[0].index)
    for column in columns:
        numeric = pd.to_numeric(column, errors="coerce")
        mask = mask & numeric.notna() & np.isfinite(numeric.to_numpy(dtype=float))
    return mask


def point_metrics(actual: pd.Series, forecast: pd.Series) -> dict[str, float | int | None]:
    """MAE, RMSE, and mean error. Mean error is actual minus forecast."""

    mask = finite_mask(actual, forecast)
    if not bool(mask.any()):
        return {"n": 0, "mae": None, "rmse": None, "mean_error": None}
    error = actual.loc[mask].to_numpy(dtype=float) - forecast.loc[mask].to_numpy(dtype=float)
    return {
        "n": int(error.size),
        "mae": float(np.mean(np.abs(error))),
        "rmse": float(math.sqrt(np.mean(error**2))),
        "mean_error": float(np.mean(error)),
    }


def pinball_loss(actual: pd.Series, quantile: pd.Series, alpha: float) -> float | None:
    """Mean pinball loss. ``alpha`` is the nominal quantile level."""

    mask = finite_mask(actual, quantile)
    if not bool(mask.any()):
        return None
    gap = actual.loc[mask].to_numpy(dtype=float) - quantile.loc[mask].to_numpy(dtype=float)
    loss = np.where(gap >= 0.0, alpha * gap, (alpha - 1.0) * gap)
    return float(np.mean(loss))


def distribution_metrics(frame: pd.DataFrame) -> dict[str, float | int | None]:
    """Pinball, 10-90 coverage and width, and the crossing rate."""

    required = finite_mask(frame["target_price_eur"], frame["q10"], frame["q50"], frame["q90"])
    if not bool(required.any()):
        return {
            "n_quantile": 0,
            "pinball_0.10": None,
            "pinball_0.50": None,
            "pinball_0.90": None,
            "pinball_sum": None,
            "p10_p90_coverage": None,
            "p10_p90_width": None,
            "quantile_crossing_rate": None,
        }
    subset = frame.loc[required]
    actual = subset["target_price_eur"]
    q10 = pd.to_numeric(subset["q10"])
    q50 = pd.to_numeric(subset["q50"])
    q90 = pd.to_numeric(subset["q90"])
    losses = {
        "pinball_0.10": pinball_loss(actual, q10, 0.1),
        "pinball_0.50": pinball_loss(actual, q50, 0.5),
        "pinball_0.90": pinball_loss(actual, q90, 0.9),
    }
    pinball_values = [value for value in losses.values() if value is not None]
    covered = (actual.to_numpy(dtype=float) >= q10.to_numpy(dtype=float)) & (
        actual.to_numpy(dtype=float) <= q90.to_numpy(dtype=float)
    )
    crossed = (q10.to_numpy(dtype=float) > q50.to_numpy(dtype=float)) | (
        q50.to_numpy(dtype=float) > q90.to_numpy(dtype=float)
    )
    return {
        "n_quantile": int(len(subset)),
        **losses,
        "pinball_sum": float(sum(pinball_values)) if pinball_values else None,
        "p10_p90_coverage": float(np.mean(covered)),
        "p10_p90_width": float(np.mean(q90.to_numpy(dtype=float) - q10.to_numpy(dtype=float))),
        "quantile_crossing_rate": float(np.mean(crossed)),
    }


def common_point_index(predictions: pd.DataFrame, model_ids: tuple[str, ...]) -> pd.Index:
    """Delivery instants where every listed model has a finite point and target."""

    if not model_ids:
        return pd.Index([])
    shared: set[tuple[str, str]] | None = None
    for model_id in model_ids:
        subset = predictions.loc[predictions["model_id"] == model_id]
        mask = finite_mask(subset["target_price_eur"], subset["point"])
        keys = {
            (_stamp(origin), _stamp(delivery))
            for origin, delivery in zip(
                subset.loc[mask, "origin_at_utc"],
                subset.loc[mask, "delivery_time_utc"],
                strict=True,
            )
        }
        shared = keys if shared is None else shared & keys
    if not shared:
        return pd.Index([])
    keys = list(
        zip(
            predictions["origin_at_utc"].map(_stamp),
            predictions["delivery_time_utc"].map(_stamp),
            strict=True,
        )
    )
    positions = [position for position, key in enumerate(keys) if key in shared]
    return predictions.index[positions]


def score_predictions(predictions: pd.DataFrame, *, model_ids: tuple[str, ...]) -> pd.DataFrame:
    """Own-sample and common-sample scores, overall and by slice."""

    if predictions.empty:
        return pd.DataFrame()
    common = common_point_index(predictions, model_ids)
    rows: list[dict[str, object]] = []
    for model_id in model_ids:
        own = predictions.loc[predictions["model_id"] == model_id]
        rows.extend(_score_block(own, model_id=model_id, sample="own"))
        rows.extend(_score_block(own.loc[own.index.intersection(common)], model_id=model_id, sample="common"))
    persistence = predictions.loc[predictions["model_id"] == "P1"]
    if not persistence.empty:
        rows.extend(_skill_rows(predictions, common, persistence))
    return pd.DataFrame(rows)


def coverage_summary(predictions: pd.DataFrame, feature_frame: pd.DataFrame) -> dict[str, object]:
    """How many origins and delivery hours received a finite forecast."""

    origins = int(pd.Series(feature_frame["origin_at_utc"]).nunique()) if not feature_frame.empty else 0
    hours = int(len(feature_frame))
    by_model: dict[str, dict[str, float | int | None]] = {}
    for model_id, subset in predictions.groupby("model_id"):
        issued = finite_mask(subset["point"])
        by_model[str(model_id)] = {
            "forecast_hours": int(issued.sum()),
            "forecast_coverage": float(issued.sum() / len(subset)) if len(subset) else None,
            "eligible_origins_with_forecast": int(subset.loc[issued, "origin_at_utc"].nunique()),
        }
    return {
        "eligible_forecast_origins": origins,
        "delivery_hours": hours,
        "by_model": by_model,
    }


def _score_block(frame: pd.DataFrame, *, model_id: str, sample: str) -> list[dict[str, object]]:
    blocks = [("all", frame)]
    if frame.empty:
        blocks = [("all", frame)]
    else:
        for column in SLICE_COLUMNS:
            for value, subset in frame.groupby(column, dropna=False):
                blocks.append((f"{column}={value}", subset))
    rows: list[dict[str, object]] = []
    for slice_name, subset in blocks:
        point = (
            point_metrics(subset["target_price_eur"], subset["point"])
            if not subset.empty
            else point_metrics(pd.Series(dtype=float), pd.Series(dtype=float))
        )
        distributed = bool(subset["produces_distribution"].any()) if not subset.empty else False
        quantiles = distribution_metrics(subset) if distributed and not subset.empty else _empty_distribution()
        if not distributed:
            quantiles = _empty_distribution()
        rows.append(
            {
                "model_id": model_id,
                "sample": sample,
                "slice": slice_name,
                **point,
                **quantiles,
            }
        )
    return rows


def _skill_rows(predictions: pd.DataFrame, common: pd.Index, persistence: pd.DataFrame) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    base = persistence.loc[persistence.index.intersection(common)].set_index(
        persistence.loc[persistence.index.intersection(common), "delivery_time_utc"].map(_stamp)
    )
    for model_id, subset in predictions.groupby("model_id"):
        aligned = subset.loc[subset.index.intersection(common)].copy()
        if aligned.empty or base.empty:
            continue
        aligned["_key"] = aligned["delivery_time_utc"].map(_stamp)
        joined_point = aligned["_key"].map(base["point"])
        own = point_metrics(aligned["target_price_eur"], aligned["point"])
        reference = point_metrics(aligned["target_price_eur"], joined_point)
        mae = own["mae"]
        reference_mae = reference["mae"]
        relative = None if mae is None or reference_mae in {None, 0} else float(mae) / float(reference_mae)
        skill = None if relative is None else 1.0 - relative
        rows.append(
            {
                "model_id": model_id,
                "sample": "common",
                "slice": "skill_against_p1",
                "n": own["n"],
                "mae": mae,
                "rmse": own["rmse"],
                "mean_error": own["mean_error"],
                "relative_mae_vs_p1": relative,
                "skill_vs_p1": skill,
                "pinball_0.10": None,
                "pinball_0.50": None,
                "pinball_0.90": None,
                "pinball_sum": None,
                "p10_p90_coverage": None,
                "p10_p90_width": None,
                "quantile_crossing_rate": None,
                "n_quantile": None,
            }
        )
    return rows


def _empty_distribution() -> dict[str, float | int | None]:
    return {
        "n_quantile": None,
        "pinball_0.10": None,
        "pinball_0.50": None,
        "pinball_0.90": None,
        "pinball_sum": None,
        "p10_p90_coverage": None,
        "p10_p90_width": None,
        "quantile_crossing_rate": None,
    }


def _stamp(value: object) -> str:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    else:
        stamp = stamp.tz_convert("UTC")
    return stamp.isoformat()
