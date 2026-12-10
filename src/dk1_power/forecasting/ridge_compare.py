"""Pooled and hour-specific ridge on the restricted price-history design.

The two architectures share the predictor columns, the training rows, the
price transform, the column centre and scale, the slope penalty, unpenalised
intercepts, the daily refit, and the autumn-hour spread. ``RIDGE-P`` estimates
one slope vector and a separate intercept for each occurrence-1 local hour.
``RIDGE-H`` estimates both the slopes and the intercept separately for each of
those hours. Column scales come from the pooled training rows so the penalty
has the same meaning in every equation.

The lag-price profile and the weekday indicators do not vary across hours of
one delivery day. Hour-specific intercepts are what let the pooled forecast
vary through that day. The comparison then isolates hour-specific slopes.

The original P2 ridge is a different historical baseline and is not modified here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from dk1_power.forecasting.features import ForecastFeatureSet
from dk1_power.forecasting.lear import ADAPTATION_ID, _repeated_hour_spread
from dk1_power.forecasting.models import (
    MODEL_VERSION,
    PredictionBatch,
    PriceHistoryModel,
    TrainingBatch,
    _fit_ridge,
    _latest_delivery,
    _reject_target_dependence,
    available_labels,
)
from dk1_power.forecasting.transforms import PriceTransform, fit_transform

RIDGE_POOLED = "RIDGE-P"
RIDGE_HOURLY = "RIDGE-H"
_SCALE_FLOOR = 1e-12


@dataclass
class _Prepared:
    transform: PriceTransform
    center: np.ndarray
    scale: np.ndarray
    per_hour: dict[int, tuple[np.ndarray, np.ndarray]]
    adjustment: float
    columns: tuple[str, ...]
    extras: tuple[str, ...]


@dataclass
class _State:
    prepared: _Prepared | None
    pooled_coef: dict[int, np.ndarray]
    hourly_coef: dict[int, np.ndarray]
    count: int
    latest: datetime | None
    cutoff: datetime | None


class RestrictedRidge(PriceHistoryModel):
    """One ridge architecture on the shared restricted design."""

    produces_distribution = False

    def __init__(
        self,
        alpha: float,
        *,
        architecture: str,
        transform: str = "identity",
        min_rows: int = 56,
        hours: tuple[int, ...] | None = None,
        feature_set: ForecastFeatureSet | None = None,
    ) -> None:
        if alpha < 0:
            raise ValueError("ridge alpha must be non-negative")
        if architecture not in {RIDGE_POOLED, RIDGE_HOURLY}:
            raise ValueError("architecture must be RIDGE-P or RIDGE-H")
        if min_rows < 2:
            raise ValueError("min_rows must be at least 2")
        self.alpha = float(alpha)
        self.architecture = architecture
        self.model_id = architecture
        self.transform_name = transform
        self.min_rows = min_rows
        self.hours = hours
        self.feature_set = feature_set if feature_set is not None else ForecastFeatureSet()
        self.feature_names = self.feature_set.design_columns()
        self._state = _State(None, {}, {}, 0, None, None)

    @property
    def model_version(self) -> str:
        return f"{MODEL_VERSION}-{ADAPTATION_ID}-{self.architecture.lower()}-{self.transform_name}-a-{self.alpha:g}"

    def fit(self, batch: TrainingBatch) -> None:
        self._state = _state_for(batch, self, self.alpha)
        self._count = self._state.count
        self._latest = self._state.latest

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target_dependence(features)
        points = _predict(features, self._state, self.architecture, self.feature_set)
        return PredictionBatch(
            model_id=self.model_id,
            model_version=self.model_version,
            produces_distribution=False,
            point=pd.Series(points, index=features.index, dtype=float),
            quantiles=None,
            trained_through_origin_at_utc=self._state.cutoff or _origin(features),
            training_label_count=self._state.count,
            training_label_latest_delivery_utc=self._state.latest,
            feature_names=self.feature_names,
        )


def fit_ridge_family(
    batch: TrainingBatch,
    alphas: tuple[float, ...],
    *,
    transform: str,
    min_rows: int,
    hours: tuple[int, ...] | None,
    feature_set: ForecastFeatureSet | None,
) -> list[RestrictedRidge]:
    """Fit every alpha of both architectures from one prepared training design."""

    prototype = RestrictedRidge(
        alphas[0],
        architecture=RIDGE_POOLED,
        transform=transform,
        min_rows=min_rows,
        hours=hours,
        feature_set=feature_set,
    )
    prepared, count, latest, cutoff = _prepare(batch, prototype)
    models: list[RestrictedRidge] = []
    for alpha in alphas:
        pooled, hourly = _coefficients(prepared, alpha)
        for architecture, pooled_coef, hourly_coef in (
            (RIDGE_POOLED, pooled, {}),
            (RIDGE_HOURLY, {}, hourly),
        ):
            model = RestrictedRidge(
                alpha,
                architecture=architecture,
                transform=transform,
                min_rows=min_rows,
                hours=hours,
                feature_set=feature_set,
            )
            model._state = _State(prepared, pooled_coef, hourly_coef, count, latest, cutoff)
            model._count = count
            model._latest = latest
            models.append(model)
    _release(prepared)
    return models


def _state_for(batch: TrainingBatch, model: RestrictedRidge, alpha: float) -> _State:
    prepared, count, latest, cutoff = _prepare(batch, model)
    pooled, hourly = _coefficients(prepared, alpha, architectures=(model.architecture,))
    _release(prepared)
    return _State(prepared, pooled, hourly, count, latest, cutoff)


def _prepare(batch: TrainingBatch, model: RestrictedRidge) -> tuple[_Prepared | None, int, datetime | None, datetime]:
    history = available_labels(batch.features, batch.label_availability_cutoff_utc)
    cutoff = batch.refit_origin_at_utc
    count = int(len(history))
    latest = _latest_delivery(history)
    if history.empty:
        return None, count, latest, cutoff
    prices = pd.to_numeric(history["target_price_eur"], errors="coerce").to_numpy(dtype=float)
    transform = fit_transform(model.transform_name, prices)
    adjustment, _pairs = _repeated_hour_spread(history)
    hours = model.hours if model.hours is not None else tuple(range(24))
    extras = model.feature_set.calendar_columns + tuple(
        name for name in model.feature_set.exogenous if name in history.columns
    )
    per_hour: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for hour in hours:
        rows = history.loc[(history["local_hour"] == hour) & (history["local_hour_occurrence"] == 1)]
        raw, complete = _raw_design(rows, model.feature_set.price_columns, extras, transform)
        target = transform.apply(pd.to_numeric(rows["target_price_eur"], errors="coerce").to_numpy(dtype=float))
        usable = complete & np.isfinite(target)
        if int(usable.sum()) < model.min_rows:
            continue
        per_hour[int(hour)] = (raw[usable], target[usable])
    if not per_hour:
        return None, count, latest, cutoff
    center, scale = _pooled_moments(per_hour)
    prepared = _Prepared(
        transform=transform,
        center=center,
        scale=scale,
        per_hour=per_hour,
        adjustment=float(adjustment),
        columns=model.feature_set.price_columns + extras,
        extras=extras,
    )
    return prepared, count, latest, cutoff


def _pooled_moments(per_hour: dict[int, tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    """Column centre and scale on the stacked ready rows, without retaining the stack."""

    width = next(iter(per_hour.values()))[0].shape[1]
    count = 0
    total = np.zeros(width)
    for raw, _target in per_hour.values():
        count += int(raw.shape[0])
        total += raw.sum(axis=0)
    center = total / count
    squared = np.zeros(width)
    for raw, _target in per_hour.values():
        squared += np.square(raw - center).sum(axis=0)
    scale = np.sqrt(squared / count)
    scale = np.where(scale < _SCALE_FLOOR, 1.0, scale)
    return center, scale


def _coefficients(
    prepared: _Prepared | None,
    alpha: float,
    architectures: tuple[str, ...] = (RIDGE_POOLED, RIDGE_HOURLY),
) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray]]:
    if prepared is None or not prepared.per_hour:
        return {}, {}
    need_pooled = RIDGE_POOLED in architectures
    need_hourly = RIDGE_HOURLY in architectures
    slopes = _shared_slopes(prepared, alpha) if need_pooled else None
    pooled: dict[int, np.ndarray] = {}
    hourly: dict[int, np.ndarray] = {}
    for hour, (raw, target) in prepared.per_hour.items():
        standardised = _standardise(raw, prepared)
        if slopes is not None:
            intercept = float(np.mean(target) - standardised.mean(axis=0) @ slopes)
            pooled[int(hour)] = np.concatenate([slopes, np.array([intercept], dtype=float)])
        if need_hourly:
            hourly[int(hour)] = _fit_ridge(standardised, target, alpha)
    return pooled, hourly


def _shared_slopes(prepared: _Prepared, alpha: float) -> np.ndarray:
    """Ridge slopes on within-hour deviations. Intercepts stay outside the penalty.

    The normal equations are accumulated one hour at a time. They are the same
    penalised least squares as stacking the demeaned hours.
    """

    width = prepared.center.shape[0]
    gram = np.zeros((width, width))
    cross = np.zeros(width)
    for raw, target in prepared.per_hour.values():
        standardised = _standardise(raw, prepared)
        centred = standardised - standardised.mean(axis=0)
        response = target - np.mean(target)
        gram += centred.T @ centred
        cross += centred.T @ response
    gram.flat[:: width + 1] += alpha
    return np.linalg.solve(gram, cross)


def _release(prepared: _Prepared | None) -> None:
    if prepared is not None:
        prepared.per_hour.clear()


def _predict(
    features: pd.DataFrame,
    state: _State,
    architecture: str,
    feature_set: ForecastFeatureSet,
) -> np.ndarray:
    points = np.full(len(features), np.nan)
    prepared = state.prepared
    if features.empty or prepared is None:
        return points
    raw, complete = _raw_design(features, feature_set.price_columns, prepared.extras, prepared.transform)
    hours = features["local_hour"].to_numpy(dtype=int)
    occurrences = features["local_hour_occurrence"].to_numpy(dtype=int)
    table = state.pooled_coef if architecture == RIDGE_POOLED else state.hourly_coef
    for hour, coef in table.items():
        mask = (hours == hour) & (occurrences == 1) & complete
        if np.any(mask):
            points[mask] = _invert(raw[mask], coef, prepared)
    hour_two = table.get(2)
    repeated = (hours == 2) & (occurrences == 2) & complete & (hour_two is not None)
    if hour_two is not None and np.any(repeated):
        points[repeated] = _invert(raw[repeated], hour_two, prepared) + prepared.adjustment
    return points


def _invert(raw: np.ndarray, coef: np.ndarray, prepared: _Prepared) -> np.ndarray:
    fitted = _standardise(raw, prepared) @ coef[:-1] + coef[-1]
    return prepared.transform.invert(fitted)


def _standardise(raw: np.ndarray, prepared: _Prepared) -> np.ndarray:
    return (raw - prepared.center) / prepared.scale


def _raw_design(
    frame: pd.DataFrame,
    price_columns: tuple[str, ...],
    extras: tuple[str, ...],
    transform: PriceTransform,
) -> tuple[np.ndarray, np.ndarray]:
    if frame.empty:
        width = len(price_columns) + len(extras)
        return np.zeros((0, width)), np.zeros(0, dtype=bool)
    if price_columns:
        price = np.column_stack([_numeric(frame, column) for column in price_columns])
    else:
        price = np.zeros((len(frame), 0))
    price = transform.apply(price)
    extra = np.column_stack([_numeric(frame, column) for column in extras]) if extras else np.zeros((len(frame), 0))
    design = np.column_stack([price, extra]) if extra.size else price
    complete = np.isfinite(design).all(axis=1) if design.shape[1] else np.ones(len(frame), dtype=bool)
    return design, complete


def _numeric(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame.columns:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)


def _origin(features: pd.DataFrame) -> datetime:
    if "origin_at_utc" not in features.columns or features.empty:
        raise ValueError("prediction features have no origin")
    stamp = pd.Timestamp(features["origin_at_utc"].iloc[0])
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.to_pydatetime()
