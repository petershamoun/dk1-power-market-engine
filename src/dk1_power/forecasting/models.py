"""Price-history benchmarks and the interface later models must implement.

P0 and P1 issue quantile forecasts. P2 issues a point forecast only. A point
forecast is not stored as a probability distribution.

Later LEAR, quantile regression, and gradient-boosting models should subclass
``PriceHistoryModel`` or follow the same ``fit`` / ``predict`` pair. They
receive a training batch whose labels are already restricted to information
available at the refit, and a prediction frame that does not contain the target.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from dk1_power.forecasting.prices import MODEL_FEATURE_COLUMNS

MODEL_VERSION = "phase2b-price-history-1"
P0_MIN_CELL = 28
P1_MIN_ERRORS = 28
QUANTILES: tuple[float, ...] = (0.1, 0.5, 0.9)
# Locked before the 2025 evaluation. Not tuned on 2025 or 2026.
RIDGE_ALPHA_GRID: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)


@dataclass
class TrainingBatch:
    """Labels and features whose targets were available at ``label_availability_cutoff_utc``."""

    features: pd.DataFrame
    refit_origin_at_utc: datetime
    label_availability_cutoff_utc: datetime


@dataclass
class PredictionBatch:
    """Issued forecasts. ``quantiles`` is None when the model has no distribution."""

    model_id: str
    model_version: str
    produces_distribution: bool
    point: pd.Series
    quantiles: dict[float, pd.Series] | None
    trained_through_origin_at_utc: datetime
    training_label_count: int
    training_label_latest_delivery_utc: datetime | None
    feature_names: tuple[str, ...]
    detail: pd.DataFrame | None = None


class PriceHistoryModel(ABC):
    """Fit on an eligible batch and predict without reading the target."""

    model_id: str
    produces_distribution: bool
    feature_names: tuple[str, ...]

    @abstractmethod
    def fit(self, batch: TrainingBatch) -> None:
        """Estimate parameters from ``batch`` only."""

    @abstractmethod
    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        """Forecast ``features``. Must not require ``target_price_eur``."""


def available_labels(frame: pd.DataFrame, cutoff: datetime) -> pd.DataFrame:
    """Rows whose target price had become available at ``cutoff``."""

    if frame.empty:
        return frame
    available = pd.to_datetime(frame["label_available_at_utc"], utc=True)
    cutoff_ts = pd.Timestamp(cutoff)
    if cutoff_ts.tzinfo is None:
        cutoff_ts = cutoff_ts.tz_localize("UTC")
    target = pd.to_numeric(frame["target_price_eur"], errors="coerce")
    mask = available.notna() & (available <= cutoff_ts) & target.notna()
    return frame.loc[mask].copy()


class EmpiricalCalendarQuantiles(PriceHistoryModel):
    """P0: empirical P10/P50/P90 by local hour, weekday, and hour occurrence.

    A cell with fewer than ``P0_MIN_CELL`` prices falls back to local hour and
    occurrence, then to the unconditional sample. Below that minimum at every
    level the hour is not forecast.
    """

    model_id = "P0"
    produces_distribution = True
    feature_names = ("local_hour", "weekday", "local_hour_occurrence")

    def __init__(self, min_cell: int = P0_MIN_CELL) -> None:
        if min_cell < 1:
            raise ValueError("min_cell must be positive")
        self.min_cell = min_cell
        self._cells: dict[tuple[int, int, int], np.ndarray] = {}
        self._hours: dict[tuple[int, int], np.ndarray] = {}
        self._global: np.ndarray | None = None
        self._global_count = 0
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    def fit(self, batch: TrainingBatch) -> None:
        history = available_labels(batch.features, batch.label_availability_cutoff_utc)
        self._cutoff = batch.refit_origin_at_utc
        self._count = int(len(history))
        self._cells = {}
        self._hours = {}
        self._global = None
        self._global_count = self._count
        self._latest = _latest_delivery(history)
        if history.empty:
            return
        prices = history["target_price_eur"].to_numpy(dtype=float)
        hours = history["local_hour"].to_numpy(dtype=int)
        weekdays = history["weekday"].to_numpy(dtype=int)
        occurrences = history["local_hour_occurrence"].to_numpy(dtype=int)
        self._global = _quantile_row(prices)
        for hour in np.unique(hours):
            for occurrence in np.unique(occurrences):
                hour_mask = (hours == hour) & (occurrences == occurrence)
                if int(hour_mask.sum()) >= self.min_cell:
                    self._hours[(int(hour), int(occurrence))] = _quantile_row(prices[hour_mask])
        for hour, weekday, occurrence in zip(hours, weekdays, occurrences, strict=True):
            key = (int(hour), int(weekday), int(occurrence))
            if key in self._cells:
                continue
            mask = (hours == hour) & (weekdays == weekday) & (occurrences == occurrence)
            if int(mask.sum()) >= self.min_cell:
                self._cells[key] = _quantile_row(prices[mask])

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target_dependence(features)
        points = []
        quantiles = {alpha: [] for alpha in QUANTILES}
        levels = []
        for row in features.itertuples(index=False):
            key = (int(row.local_hour), int(row.weekday), int(row.local_hour_occurrence))
            hour_key = (int(row.local_hour), int(row.local_hour_occurrence))
            chosen = self._cells.get(key)
            level = "hour_weekday_occurrence"
            if chosen is None:
                chosen = self._hours.get(hour_key)
                level = "hour_occurrence"
            if chosen is None and self._global is not None and self._global_count >= self.min_cell:
                chosen = self._global
                level = "unconditional"
            if chosen is None:
                points.append(np.nan)
                for alpha in QUANTILES:
                    quantiles[alpha].append(np.nan)
                levels.append("unavailable")
                continue
            points.append(float(chosen[1]))
            for alpha, value in zip(QUANTILES, chosen, strict=True):
                quantiles[alpha].append(float(value))
            levels.append(level)
        index = features.index
        return PredictionBatch(
            model_id=self.model_id,
            model_version=MODEL_VERSION,
            produces_distribution=True,
            point=_series(points, index),
            quantiles={alpha: _series(values, index) for alpha, values in quantiles.items()},
            trained_through_origin_at_utc=self._cutoff or _fallback_time(features),
            training_label_count=self._count,
            training_label_latest_delivery_utc=self._latest,
            feature_names=self.feature_names,
            detail=pd.DataFrame({"p0_cell": levels}, index=index),
        )


class PersistenceWithErrorQuantiles(PriceHistoryModel):
    """P1: previous-delivery-day price, with error quantiles from earlier forecasts.

    The point forecast is the same local clock on the previous delivery day.
    P10, P50 and P90 are that point plus the empirical quantiles of past
    persistence errors. Those errors are computed in ``fit`` from rows whose
    targets were already available. P50 equals the point forecast only when
    the median past error is zero.
    """

    model_id = "P1"
    produces_distribution = True
    feature_names = ("prev_delivery_day_same_clock",)

    def __init__(self, min_errors: int = P1_MIN_ERRORS) -> None:
        if min_errors < 1:
            raise ValueError("min_errors must be positive")
        self.min_errors = min_errors
        self._error_quantiles: np.ndarray | None = None
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    def fit(self, batch: TrainingBatch) -> None:
        history = available_labels(batch.features, batch.label_availability_cutoff_utc)
        self._cutoff = batch.refit_origin_at_utc
        self._latest = _latest_delivery(history)
        point = pd.to_numeric(history["prev_delivery_day_same_clock"], errors="coerce")
        target = pd.to_numeric(history["target_price_eur"], errors="coerce")
        errors = (target - point).to_numpy(dtype=float)
        finite = errors[np.isfinite(errors)]
        self._count = int(finite.size)
        if finite.size >= self.min_errors:
            self._error_quantiles = _quantile_row(finite)
        else:
            self._error_quantiles = None

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target_dependence(features)
        point = pd.to_numeric(features["prev_delivery_day_same_clock"], errors="coerce")
        quantiles = None
        if self._error_quantiles is not None:
            quantiles = {
                alpha: point + float(shift) for alpha, shift in zip(QUANTILES, self._error_quantiles, strict=True)
            }
        return PredictionBatch(
            model_id=self.model_id,
            model_version=MODEL_VERSION,
            produces_distribution=self._error_quantiles is not None,
            point=point,
            quantiles=quantiles,
            trained_through_origin_at_utc=self._cutoff or _fallback_time(features),
            training_label_count=self._count,
            training_label_latest_delivery_utc=self._latest,
            feature_names=self.feature_names,
        )


class RidgeAutoregression(PriceHistoryModel):
    """P2: ridge regression on eligible price lags and calendar features.

    The intercept is not penalised. Columns are standardised on the training
    batch. Predictions are not clipped, so negative prices can be forecast.
    This model does not issue quantiles.
    """

    model_id = "P2"
    produces_distribution = False
    feature_names = MODEL_FEATURE_COLUMNS

    def __init__(self, alpha: float) -> None:
        if alpha < 0:
            raise ValueError("ridge alpha must be non-negative")
        self.alpha = float(alpha)
        self._coef: np.ndarray | None = None
        self._center: np.ndarray | None = None
        self._scale: np.ndarray | None = None
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    @property
    def model_version(self) -> str:
        return f"{MODEL_VERSION}-ridge-{self.alpha:g}"

    def fit(self, batch: TrainingBatch) -> None:
        history = available_labels(batch.features, batch.label_availability_cutoff_utc)
        self._cutoff = batch.refit_origin_at_utc
        self._latest = _latest_delivery(history)
        self._coef = None
        design = _complete_design(history, self.feature_names)
        self._count = int(design.shape[0])
        if design.shape[0] <= len(self.feature_names):
            return
        target = design["target_price_eur"].to_numpy(dtype=float)
        matrix = design.loc[:, list(self.feature_names)].to_numpy(dtype=float)
        self._center = matrix.mean(axis=0)
        scale = matrix.std(axis=0)
        scale = np.where(scale < 1e-12, 1.0, scale)
        self._scale = scale
        standardised = (matrix - self._center) / self._scale
        self._coef = _fit_ridge(standardised, target, self.alpha)

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target_dependence(features)
        index = features.index
        values = np.full(len(features), np.nan)
        if self._coef is not None and self._center is not None and self._scale is not None:
            matrix = features.loc[:, list(self.feature_names)].apply(pd.to_numeric, errors="coerce")
            valid = matrix.notna().all(axis=1).to_numpy()
            if valid.any():
                standardised = (matrix.to_numpy(dtype=float)[valid] - self._center) / self._scale
                values[valid] = standardised @ self._coef[:-1] + self._coef[-1]
        point = pd.Series(values, index=index, dtype=float)
        return PredictionBatch(
            model_id=self.model_id,
            model_version=self.model_version,
            produces_distribution=False,
            point=point,
            quantiles=None,
            trained_through_origin_at_utc=self._cutoff or _fallback_time(features),
            training_label_count=self._count,
            training_label_latest_delivery_utc=self._latest,
            feature_names=self.feature_names,
        )


def _fit_ridge(standardised: np.ndarray, target: np.ndarray, alpha: float) -> np.ndarray:
    """Ridge coefficients with an unpenalised intercept in the last position."""

    rows = standardised.shape[0]
    design = np.column_stack([standardised, np.ones(rows)])
    penalty = np.eye(design.shape[1])
    penalty[-1, -1] = 0.0
    gram = design.T @ design + alpha * penalty
    return np.linalg.solve(gram, design.T @ target)


def _quantile_row(values: np.ndarray) -> np.ndarray:
    return np.quantile(values, QUANTILES, method="linear")


def _complete_design(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    if frame.empty:
        return frame
    numeric = frame.loc[:, ["target_price_eur", *columns]].apply(pd.to_numeric, errors="coerce")
    return numeric.dropna()


def _latest_delivery(frame: pd.DataFrame) -> datetime | None:
    if frame.empty or "delivery_time_utc" not in frame.columns:
        return None
    latest = pd.to_datetime(frame["delivery_time_utc"], utc=True).max()
    if pd.isna(latest):
        return None
    return latest.to_pydatetime()


def _series(values: list[float], index: pd.Index) -> pd.Series:
    return pd.Series(values, index=index, dtype=float)


def _fallback_time(features: pd.DataFrame) -> datetime:
    if "origin_at_utc" in features.columns and not features.empty:
        stamp = pd.Timestamp(features["origin_at_utc"].iloc[0])
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        return stamp.to_pydatetime()
    raise ValueError("prediction features have no origin")


def _reject_target_dependence(features: pd.DataFrame) -> None:
    if "target_price_eur" in features.columns:
        raise ValueError("predict() received target_price_eur; the target is not a feature")
