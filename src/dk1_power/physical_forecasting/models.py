"""Point-forecast ladder for physical volumes.

S0 is a seasonal mean. S1 is persistence of a settlement label that had
already passed the embargo. S2 is ridge on the pre-specified weather and
calendar columns. S3 adds the power-curve and temperature-square transforms.
None of them clips a negative generation forecast.

S4 would be gradient boosting. LightGBM is the appropriate implementation and
it is not a locked dependency. This change does not edit the lockfile, so S4
refuses to fit rather than shipping an untested booster.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from dk1_power.forecasting.origin import as_utc
from dk1_power.physical_forecasting import MODEL_FAMILY
from dk1_power.physical_forecasting.errors import DependencyNotLocked
from dk1_power.physical_forecasting.features import append_power_curve, power_curve_names

MIN_SEASONAL_CELL = 28
RIDGE_ALPHA_GRID: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)


@dataclass
class TrainingBatch:
    """Labels whose settlement clock is at or before the refit origin."""

    features: pd.DataFrame
    refit_origin_at_utc: datetime
    label_availability_cutoff_utc: datetime


@dataclass
class PredictionBatch:
    """Issued point forecasts. These rungs do not issue quantile distributions."""

    model_id: str
    model_version: str
    point: pd.Series
    feature_names: tuple[str, ...]
    training_label_count: int
    training_label_latest_delivery_utc: datetime | None
    trained_through_origin_at_utc: datetime


class PhysicalModel(ABC):
    """Fit on an eligible batch and predict without reading ``target_mwh``."""

    model_id: str
    feature_names: tuple[str, ...]
    requires_weather: bool

    @abstractmethod
    def fit(self, batch: TrainingBatch) -> None:
        """Estimate parameters from ``batch`` only."""

    @abstractmethod
    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        """Forecast ``features``. Must not require the target."""


class SeasonalMean(PhysicalModel):
    """S0: mean generation by month, local hour and hour occurrence.

    A cell with fewer than ``min_cell`` labels falls back to local hour and
    occurrence, then to the unconditional mean. The model does not read weather.
    """

    model_id = "S0"
    requires_weather = False
    feature_names = ("month", "local_hour", "local_hour_occurrence")

    def __init__(self, min_cell: int = MIN_SEASONAL_CELL) -> None:
        if min_cell < 1:
            raise ValueError("min_cell must be positive")
        self.min_cell = min_cell
        self._cells: dict[tuple[int, int, int], float] = {}
        self._hours: dict[tuple[int, int], float] = {}
        self._global: float | None = None
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    @property
    def model_version(self) -> str:
        return f"{MODEL_FAMILY}-seasonal-month-hour"

    def fit(self, batch: TrainingBatch) -> None:
        history = eligible_labels(batch.features, batch.label_availability_cutoff_utc)
        self._cutoff = as_utc(batch.refit_origin_at_utc)
        _remember_training(self, history)
        self._cells = {}
        self._hours = {}
        self._global = None
        if history.empty:
            return
        target = history["target_mwh"].to_numpy(dtype=float)
        month = history["month"].to_numpy(dtype=int)
        hour = history["local_hour"].to_numpy(dtype=int)
        occurrence = history["local_hour_occurrence"].to_numpy(dtype=int)
        if target.size >= self.min_cell:
            self._global = float(np.mean(target))
        for hour_value in np.unique(hour):
            for occurrence_value in np.unique(occurrence):
                mask = (hour == hour_value) & (occurrence == occurrence_value)
                if int(mask.sum()) >= self.min_cell:
                    self._hours[(int(hour_value), int(occurrence_value))] = float(np.mean(target[mask]))
        for month_value, hour_value, occurrence_value in zip(month, hour, occurrence, strict=True):
            key = (int(month_value), int(hour_value), int(occurrence_value))
            if key in self._cells:
                continue
            mask = (month == month_value) & (hour == hour_value) & (occurrence == occurrence_value)
            if int(mask.sum()) >= self.min_cell:
                self._cells[key] = float(np.mean(target[mask]))

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target(features)
        values = np.full(len(features), np.nan)
        if not features.empty:
            month = features["month"].to_numpy(dtype=int)
            hour = features["local_hour"].to_numpy(dtype=int)
            occurrence = features["local_hour_occurrence"].to_numpy(dtype=int)
            for index in range(len(features)):
                key = (int(month[index]), int(hour[index]), int(occurrence[index]))
                hour_key = (int(hour[index]), int(occurrence[index]))
                if key in self._cells:
                    values[index] = self._cells[key]
                elif hour_key in self._hours:
                    values[index] = self._hours[hour_key]
                elif self._global is not None:
                    values[index] = self._global
        return _prediction(self, features, values)


class EligiblePersistence(PhysicalModel):
    """S1: the latest same local clock whose settlement label was already eligible.

    The lag is not one day. Under the D+16 embargo, yesterday's generation is
    not known at 11:00 Europe/Copenhagen on D-1.
    """

    model_id = "S1"
    requires_weather = False
    feature_names = ("persistence_mwh",)

    def __init__(self) -> None:
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    @property
    def model_version(self) -> str:
        return f"{MODEL_FAMILY}-persistence-eligible"

    def fit(self, batch: TrainingBatch) -> None:
        history = eligible_labels(batch.features, batch.label_availability_cutoff_utc)
        point = (
            pd.to_numeric(history["persistence_mwh"], errors="coerce") if not history.empty else pd.Series(dtype=float)
        )
        _remember_training(self, history)
        self._count = int(point.notna().sum()) if not history.empty else 0
        self._cutoff = as_utc(batch.refit_origin_at_utc)

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target(features)
        point = pd.to_numeric(features["persistence_mwh"], errors="coerce").to_numpy(dtype=float)
        return _prediction(self, features, point)


class RidgeVolume(PhysicalModel):
    """S2: ridge on one pre-specified representation. The intercept is not penalised."""

    model_id = "S2"
    requires_weather = True

    def __init__(self, feature_names: tuple[str, ...], alpha: float, *, structure: str, representation: str) -> None:
        if alpha < 0:
            raise ValueError("ridge alpha must be non-negative")
        if structure not in {"pooled", "hour"}:
            raise ValueError("structure must be pooled or hour")
        self.feature_names = feature_names
        self.alpha = float(alpha)
        self.structure = structure
        self.representation = representation
        self._coef: np.ndarray | None = None
        self._center: np.ndarray | None = None
        self._scale: np.ndarray | None = None
        self._by_hour: dict[tuple[int, int], tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._count = 0
        self._latest: datetime | None = None
        self._cutoff: datetime | None = None

    @property
    def model_version(self) -> str:
        return f"{MODEL_FAMILY}-ridge-linear-a{self.alpha:g}-rep-{self.representation}-{self.structure}"

    def fit(self, batch: TrainingBatch) -> None:
        history = _weather_training(batch, self.feature_names)
        self._cutoff = as_utc(batch.refit_origin_at_utc)
        _remember_training(self, history)
        self._coef = None
        self._by_hour = {}
        if self.structure == "pooled":
            fitted = _fit_frame(history, self.feature_names, self.alpha)
            if fitted is not None:
                self._coef, self._center, self._scale = fitted
            return
        for key, group in history.groupby(["local_hour", "local_hour_occurrence"], sort=False):
            fitted = _fit_frame(group, self.feature_names, self.alpha)
            if fitted is not None:
                self._by_hour[(int(key[0]), int(key[1]))] = fitted

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        _reject_target(features)
        values = np.full(len(features), np.nan)
        if features.empty:
            return _prediction(self, features, values)
        if self.structure == "pooled":
            if self._coef is not None and self._center is not None and self._scale is not None:
                _write_ridge(features, self.feature_names, self._coef, self._center, self._scale, values, None)
            return _prediction(self, features, values)
        hour = features["local_hour"].to_numpy(dtype=int)
        occurrence = features["local_hour_occurrence"].to_numpy(dtype=int)
        for key, (coef, center, scale) in self._by_hour.items():
            mask = (hour == key[0]) & (occurrence == key[1])
            if mask.any():
                _write_ridge(features, self.feature_names, coef, center, scale, values, mask)
        return _prediction(self, features, values)


class PhysicalRidge(RidgeVolume):
    """S3: S2 plus power-curve transforms of mask-mean speed and temperature squared.

    Cut-in, rated and cut-out speeds are fixed conventions. They are not a
    plant power curve and they were not estimated from DK1 generation.
    """

    model_id = "S3"

    def __init__(self, feature_names: tuple[str, ...], alpha: float, *, structure: str, representation: str) -> None:
        expanded = feature_names + power_curve_names(feature_names)
        super().__init__(expanded, alpha, structure=structure, representation=representation)

    @property
    def model_version(self) -> str:
        return f"{MODEL_FAMILY}-ridge-physical-a{self.alpha:g}-rep-{self.representation}-{self.structure}"

    def fit(self, batch: TrainingBatch) -> None:
        batch = TrainingBatch(
            features=_with_power_curve(batch.features),
            refit_origin_at_utc=batch.refit_origin_at_utc,
            label_availability_cutoff_utc=batch.label_availability_cutoff_utc,
        )
        super().fit(batch)

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        return super().predict(_with_power_curve(features))


class GradientBoostingRung(PhysicalModel):
    """S4 is specified and not fitted.

    A boosted tree is a reasonable next rung for wind-direction interactions.
    LightGBM is the library named for that rung. It is not locked in this
    repository, and this change does not add it.
    """

    model_id = "S4"
    requires_weather = True
    feature_names = ()

    @property
    def model_version(self) -> str:
        return f"{MODEL_FAMILY}-boosting-not-locked"

    def fit(self, batch: TrainingBatch) -> None:
        raise DependencyNotLocked(
            "S4 gradient boosting is not fitted. LightGBM is not a locked dependency, "
            "and this change does not edit pyproject.toml or uv.lock."
        )

    def predict(self, features: pd.DataFrame) -> PredictionBatch:
        raise DependencyNotLocked("S4 gradient boosting is not fitted. LightGBM is not a locked dependency.")


def eligible_labels(frame: pd.DataFrame, cutoff: datetime) -> pd.DataFrame:
    """Rows whose settlement label was available at ``cutoff`` and is finite."""

    if frame.empty:
        return frame
    available = pd.to_datetime(frame["label_available_at_utc"], utc=True)
    cutoff_stamp = pd.Timestamp(as_utc(cutoff))
    target = pd.to_numeric(frame["target_mwh"], errors="coerce")
    mask = available.notna() & (available <= cutoff_stamp) & target.notna()
    return frame.loc[mask].copy()


def _weather_training(batch: TrainingBatch, feature_names: tuple[str, ...]) -> pd.DataFrame:
    history = eligible_labels(batch.features, batch.label_availability_cutoff_utc)
    if history.empty:
        return history
    history = history.loc[_feature_clock_ok(history)].copy()
    return _complete(history, feature_names)


def _feature_clock_ok(frame: pd.DataFrame) -> pd.Series:
    if "feature_available_at_utc" not in frame.columns or "origin_at_utc" not in frame.columns:
        return pd.Series(False, index=frame.index)
    available = pd.to_datetime(frame["feature_available_at_utc"], utc=True)
    origin = pd.to_datetime(frame["origin_at_utc"], utc=True)
    return available.notna() & origin.notna() & (available <= origin)


def _complete(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    if frame.empty:
        return frame
    numeric = frame.loc[:, ["target_mwh", *columns]].apply(pd.to_numeric, errors="coerce")
    keep = numeric.notna().all(axis=1)
    return frame.loc[keep.to_numpy()].copy()


def _fit_frame(
    frame: pd.DataFrame, feature_names: tuple[str, ...], alpha: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    if len(frame) <= len(feature_names):
        return None
    target = pd.to_numeric(frame["target_mwh"], errors="coerce").to_numpy(dtype=float)
    matrix = frame.loc[:, list(feature_names)].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(matrix).all() or not np.isfinite(target).all():
        return None
    center = matrix.mean(axis=0)
    scale = matrix.std(axis=0)
    scale = np.where(scale < 1e-12, 1.0, scale)
    standardised = (matrix - center) / scale
    return _fit_ridge(standardised, target, alpha), center, scale


def _write_ridge(
    features: pd.DataFrame,
    feature_names: tuple[str, ...],
    coef: np.ndarray,
    center: np.ndarray,
    scale: np.ndarray,
    values: np.ndarray,
    mask: np.ndarray | None,
) -> None:
    matrix = features.loc[:, list(feature_names)].apply(pd.to_numeric, errors="coerce")
    valid = matrix.notna().all(axis=1).to_numpy()
    if mask is not None:
        valid = valid & mask
    if not valid.any():
        return
    standardised = (matrix.to_numpy(dtype=float)[valid] - center) / scale
    values[valid] = standardised @ coef[:-1] + coef[-1]


def _fit_ridge(standardised: np.ndarray, target: np.ndarray, alpha: float) -> np.ndarray:
    design = np.column_stack([standardised, np.ones(standardised.shape[0])])
    penalty = np.eye(design.shape[1])
    penalty[-1, -1] = 0.0
    gram = design.T @ design + alpha * penalty
    return np.linalg.solve(gram, design.T @ target)


def _with_power_curve(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    columns = {name: frame[name].to_numpy(dtype=float) for name in frame.columns if _numeric_column(frame[name])}
    added = append_power_curve(columns)
    if not added:
        return frame
    out = frame.copy()
    for name, values in added.items():
        out[name] = values
    return out


def _numeric_column(series: pd.Series) -> bool:
    if series.empty:
        return True
    return pd.api.types.is_numeric_dtype(series)


def _reject_target(features: pd.DataFrame) -> None:
    if "target_mwh" in features.columns:
        raise ValueError("prediction frame contains target_mwh")


def _remember_training(model: PhysicalModel, history: pd.DataFrame) -> None:
    """Store the rows actually offered to this fit.

    ``_latest`` is the latest delivery timestamp among those rows.
    ``_available_through`` is the latest reconstructed label-availability
    timestamp, which is later than that delivery and not a substitute for it.
    """

    model._count = int(len(history))
    model._latest = _latest_timestamp(history, "delivery_time_utc")
    model._available_through = _latest_timestamp(history, "label_available_at_utc")


def _latest_delivery(frame: pd.DataFrame) -> datetime | None:
    return _latest_timestamp(frame, "delivery_time_utc")


def _latest_timestamp(frame: pd.DataFrame, column: str) -> datetime | None:
    if frame.empty or column not in frame.columns:
        return None
    stamps = pd.to_datetime(frame[column], utc=True)
    if stamps.isna().all():
        return None
    return as_utc(stamps.max().to_pydatetime())


def _prediction(model: PhysicalModel, features: pd.DataFrame, values: np.ndarray) -> PredictionBatch:
    cutoff = getattr(model, "_cutoff", None)
    origin = cutoff if isinstance(cutoff, datetime) else _fallback_origin(features)
    return PredictionBatch(
        model_id=model.model_id,
        model_version=model.model_version,
        point=pd.Series(values, index=features.index, dtype=float),
        feature_names=model.feature_names,
        training_label_count=int(getattr(model, "_count", 0)),
        training_label_latest_delivery_utc=getattr(model, "_latest", None),
        trained_through_origin_at_utc=origin,
    )


def _fallback_origin(features: pd.DataFrame) -> datetime:
    if features.empty or "origin_at_utc" not in features.columns:
        raise ValueError("a prediction needs an origin")
    return as_utc(pd.Timestamp(features["origin_at_utc"].iloc[0]).to_pydatetime())
