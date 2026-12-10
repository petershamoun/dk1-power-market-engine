"""LEAR and elastic-net benchmarks for Danish delivery days.

Canonical LEAR, as used by Uniejewski, Nowotarski and Weron (2016) and by
the Lago, Marcjasz, De Schutter and Weron (2021) open-access benchmark,
assumes 24 hours in every day. It estimates one LASSO per hour. The
regressors are the 24 hourly prices on days d-1, d-2, d-3 and d-7, plus
day-ahead forecasts of exogenous fundamentals when those forecasts exist.
The reference software chooses the penalty by AIC along the LARS path.

``dk1_dst_lear`` uses that same LARS-AIC estimator, the same four lag days
and the same 24 occurrence-1 hours. It does not assume a 24-hour day. A
missing hour stays missing and the row is left out of that fit. The second
autumn occurrence of local 02:00 is a separate target. Its forecast is the
occurrence-1 hour-2 forecast plus the mean spread between the two
occurrences on training days only. No exogenous series is included yet.
``ForecastFeatureSet`` is where a later neighbouring price, weather forecast
or physical forecast is registered, after its availability timestamp has been
checked.

The elastic-net model uses the same adapted design. Its L1 weight is not 1,
so it is not a LEAR. The weight is chosen on 2024 and then frozen.
"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

from dk1_power.forecasting.features import ForecastFeatureSet
from dk1_power.forecasting.models import (
    MODEL_VERSION,
    PredictionBatch,
    PriceHistoryModel,
    TrainingBatch,
    _latest_delivery,
    _reject_target_dependence,
    available_labels,
)
from dk1_power.forecasting.penalised import FitCache, PenalisedFit, fit_penalised
from dk1_power.forecasting.transforms import IDENTITY, PriceTransform, fit_transform

# Locked grid. AIC chooses inside each training sample. Not tuned on 2025 or 2026.
PENALTY_ALPHA_GRID: tuple[float, ...] = (1e-4, 1e-2, 1.0, 100.0)
LEAR_MIN_ROWS = 56
ADAPTATION_ID = "dk1_dst_lear"
CANONICAL_ESTIMATOR = "lasso_lars_aic"
IMPLEMENTED_ESTIMATOR = "sklearn_lasso_lars_ic"
ELASTIC_NET_ESTIMATOR = "sklearn_coordinate_descent_aic"


class _PenalisedHourlyModel(PriceHistoryModel):
    """One equation per occurrence-1 local hour, in the adapted LEAR design."""

    produces_distribution = False

    def __init__(
        self,
        *,
        l1_ratio: float,
        transform: str = "identity",
        min_rows: int = LEAR_MIN_ROWS,
        alphas: tuple[float, ...] = PENALTY_ALPHA_GRID,
        hours: tuple[int, ...] | None = None,
        feature_set: ForecastFeatureSet | None = None,
        cache: FitCache | None = None,
    ) -> None:
        if min_rows < 2:
            raise ValueError("min_rows must be at least 2")
        if hours is not None and any(hour < 0 or hour > 23 for hour in hours):
            raise ValueError("hours must be local hours 0 through 23")
        self.l1_ratio = float(l1_ratio)
        self.transform_name = transform
        self.min_rows = min_rows
        self.alphas = alphas
        self.hours = hours
        self.cache = cache
        self.feature_set = feature_set if feature_set is not None else ForecastFeatureSet()
        self.feature_names = self.feature_set.design_columns()
        self._clocks: dict[tuple[int, int], PenalisedFit] = {}
        self._transform = IDENTITY
        self._adjustment = 0.0
        self._adjustment_n = 0
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None
        self._price_columns = self.feature_set.price_columns
        self._exogenous: tuple[str, ...] = ()

    @property
    def model_version(self) -> str:
        return f"{MODEL_VERSION}-{ADAPTATION_ID}-{self.model_id.lower()}-{self.transform_name}-l1-{self.l1_ratio:g}"

    def fit(self, batch: TrainingBatch) -> None:
        history = available_labels(batch.features, batch.label_availability_cutoff_utc)
        self._cutoff = batch.refit_origin_at_utc
        self._count = int(len(history))
        self._latest = _latest_delivery(history)
        self._clocks = {}
        self._adjustment = 0.0
        self._adjustment_n = 0
        if history.empty:
            self._transform = IDENTITY
            return
        prices = pd.to_numeric(history["target_price_eur"], errors="coerce").to_numpy(dtype=float)
        self._transform = fit_transform(self.transform_name, prices)
        self._adjustment, self._adjustment_n = _repeated_hour_spread(history)
        hours = self.hours if self.hours is not None else tuple(range(24))
        self._exogenous = tuple(name for name in self.feature_set.exogenous if name in history.columns)
        prepared = _hour_problems(history, self, hours)
        self._clocks = {
            key: fit_penalised(design, target, alphas=self.alphas, l1_ratio=self.l1_ratio, cache=self.cache)
            for key, design, target in prepared
        }

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target_dependence(features)
        points = np.full(len(features), np.nan)
        if not features.empty and self._clocks:
            hours = features["local_hour"].to_numpy(dtype=int)
            occurrences = features["local_hour_occurrence"].to_numpy(dtype=int)
            extras = self.feature_set.calendar_columns + self._exogenous
            design, complete = _design(features, self._price_columns, extras, self._transform)
            for (hour, occurrence), fitted in self._clocks.items():
                if occurrence != 1:
                    continue
                mask = (hours == hour) & (occurrences == 1) & complete
                if np.any(mask):
                    raw = design[mask] @ fitted.coef + fitted.intercept
                    points[mask] = self._transform.invert(raw)
            repeated = self._clocks.get((2, 1))
            repeated_mask = (hours == 2) & (occurrences == 2) & complete
            if repeated is not None and np.any(repeated_mask):
                raw = design[repeated_mask] @ repeated.coef + repeated.intercept
                points[repeated_mask] = self._transform.invert(raw) + self._adjustment
        return PredictionBatch(
            model_id=self.model_id,
            model_version=self.model_version,
            produces_distribution=False,
            point=pd.Series(points, index=features.index, dtype=float),
            quantiles=None,
            trained_through_origin_at_utc=self._cutoff or _fallback_origin(features),
            training_label_count=self._count,
            training_label_latest_delivery_utc=self._latest,
            feature_names=self.feature_names,
        )


class LassoEstimatedAutoregression(_PenalisedHourlyModel):
    """Pure L1 model. The canonical LEAR penalty, on the Danish day definition."""

    model_id = "LEAR"

    def __init__(self, **kwargs: object) -> None:
        super().__init__(l1_ratio=1.0, **kwargs)  # type: ignore[arg-type]


class ElasticNetAutoregression(_PenalisedHourlyModel):
    """Same adapted design with an L1 weight strictly below 1."""

    model_id = "EN"

    def __init__(self, l1_ratio: float, **kwargs: object) -> None:
        if not 0.0 < l1_ratio < 1.0:
            raise ValueError("elastic-net l1_ratio must be strictly between 0 and 1")
        super().__init__(l1_ratio=l1_ratio, **kwargs)  # type: ignore[arg-type]


def fit_elastic_net_ratios(
    batch: TrainingBatch,
    ratios: tuple[float, ...],
    *,
    transform: str,
    min_rows: int,
    alphas: tuple[float, ...],
    hours: tuple[int, ...] | None,
    feature_set: ForecastFeatureSet | None,
    cache: FitCache | None,
) -> list[ElasticNetAutoregression]:
    """Fit every L1 weight on one shared design. The estimator is unchanged."""

    prototype = ElasticNetAutoregression(
        l1_ratio=ratios[0],
        transform=transform,
        min_rows=min_rows,
        alphas=alphas,
        hours=hours,
        feature_set=feature_set,
        cache=cache,
    )
    prototype.fit(batch)
    history = available_labels(batch.features, batch.label_availability_cutoff_utc)
    hour_list = prototype.hours if prototype.hours is not None else tuple(range(24))
    problems = _hour_problems(history, prototype, hour_list) if not history.empty else []
    fitted = [prototype]
    for ratio in ratios[1:]:
        model = ElasticNetAutoregression(
            l1_ratio=ratio,
            transform=transform,
            min_rows=min_rows,
            alphas=alphas,
            hours=hours,
            feature_set=feature_set,
            cache=cache,
        )
        model._cutoff = prototype._cutoff
        model._count = prototype._count
        model._latest = prototype._latest
        model._transform = prototype._transform
        model._adjustment = prototype._adjustment
        model._adjustment_n = prototype._adjustment_n
        model._exogenous = prototype._exogenous
        model._clocks = {
            key: fit_penalised(design, target, alphas=alphas, l1_ratio=ratio, cache=cache)
            for key, design, target in problems
        }
        fitted.append(model)
    return fitted


def _hour_problems(
    history: pd.DataFrame,
    model: _PenalisedHourlyModel,
    hours: tuple[int, ...],
) -> list[tuple[tuple[int, int], np.ndarray, np.ndarray]]:
    if history.empty:
        return []
    extras = model.feature_set.calendar_columns + model._exogenous
    problems: list[tuple[tuple[int, int], np.ndarray, np.ndarray]] = []
    for hour in hours:
        rows = history.loc[(history["local_hour"] == hour) & (history["local_hour_occurrence"] == 1)]
        if len(rows) < model.min_rows:
            continue
        design, complete = _design(rows, model._price_columns, extras, model._transform)
        observed = pd.to_numeric(rows["target_price_eur"], errors="coerce").to_numpy(dtype=float)
        target = model._transform.apply(observed)
        usable = complete & np.isfinite(target)
        if int(usable.sum()) < model.min_rows:
            continue
        problems.append(((int(hour), 1), design[usable], target[usable]))
    return problems


def _design(
    frame: pd.DataFrame,
    price_columns: tuple[str, ...],
    exogenous: tuple[str, ...],
    transform: PriceTransform,
) -> tuple[np.ndarray, np.ndarray]:
    if price_columns:
        price = np.column_stack([_numeric(frame, column) for column in price_columns])
    else:
        price = np.zeros((len(frame), 0))
    price = transform.apply(price)
    if exogenous:
        extra = np.column_stack([_numeric(frame, column) for column in exogenous])
    else:
        extra = np.zeros((len(frame), 0))
    if extra.size:
        design = np.column_stack([price, extra])
    else:
        design = price
    complete = np.isfinite(design).all(axis=1) if design.shape[1] else np.ones(len(frame), dtype=bool)
    return design, complete


def _numeric(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame.columns:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)


def _repeated_hour_spread(history: pd.DataFrame) -> tuple[float, int]:
    columns = ["delivery_local_date", "target_price_eur"]
    first = history.loc[(history["local_hour"] == 2) & (history["local_hour_occurrence"] == 1), columns]
    second = history.loc[(history["local_hour"] == 2) & (history["local_hour_occurrence"] == 2), columns]
    if first.empty or second.empty:
        return 0.0, 0
    merged = first.merge(second, on="delivery_local_date", suffixes=("_occ1", "_occ2"))
    later = pd.to_numeric(merged["target_price_eur_occ2"], errors="coerce")
    earlier = pd.to_numeric(merged["target_price_eur_occ1"], errors="coerce")
    spread = later - earlier
    finite = spread.to_numpy(dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return 0.0, 0
    return float(np.mean(finite)), int(finite.size)


def _fallback_origin(features: pd.DataFrame) -> datetime:
    if "origin_at_utc" not in features.columns or features.empty:
        raise ValueError("prediction features have no origin")
    stamp = pd.Timestamp(features["origin_at_utc"].iloc[0])
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.to_pydatetime()
