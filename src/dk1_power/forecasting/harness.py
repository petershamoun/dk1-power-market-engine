"""Chronological walk-forward fitting.

An expanding window is the default. A rolling window is optional and uses
whatever eligible history exists: a short verified sample is not rejected for
being shorter than three years. The default refit is the first origin of each
ISO week. Daily refit is available for models whose specification says so.
Random splits are not implemented.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.forecasting.models import PriceHistoryModel, TrainingBatch, available_labels
from dk1_power.forecasting.origin import as_utc
from dk1_power.forecasting.periods import period_name

TARGET_COLUMNS = ("target_price_eur", "label_available_at_utc")


def eligible_training_rows(
    frame: pd.DataFrame,
    *,
    refit_origin_at_utc: datetime,
    window: str = "expanding",
    rolling_days: int | None = None,
    history_start: date = date(2020, 1, 1),
) -> pd.DataFrame:
    """Training rows whose labels were available at the refit origin.

    The delivery date must also fall on or after ``history_start``. A rolling
    window drops older deliveries. It does not require a minimum span.
    """

    if window not in {"expanding", "rolling"}:
        raise ValueError("window must be expanding or rolling")
    if window == "rolling" and (rolling_days is None or rolling_days < 1):
        raise ValueError("rolling_days must be a positive integer for a rolling window")
    history = available_labels(frame, refit_origin_at_utc)
    if history.empty:
        return history
    local_dates = pd.to_datetime(history["delivery_local_date"]).dt.date
    history = history.loc[local_dates >= history_start]
    if window == "rolling":
        assert rolling_days is not None
        earliest = as_utc(refit_origin_at_utc) - timedelta(days=rolling_days)
        delivery = pd.to_datetime(history["delivery_time_utc"], utc=True)
        history = history.loc[delivery >= pd.Timestamp(earliest)]
    return history


def walk_forward(
    frame: pd.DataFrame,
    factory: Callable[[], PriceHistoryModel],
    *,
    window: str = "expanding",
    rolling_days: int | None = None,
    history_start: date = date(2020, 1, 1),
    refit: str = "weekly",
    predict_delivery_start: date | None = None,
    progress: Callable[[str], None] | None = None,
    progress_label: str = "walk-forward",
) -> pd.DataFrame:
    """Issue one forecast per row, refitting on eligible labels only.

    ``refit="weekly"`` is the Phase 2B schedule. ``refit="daily"`` refits at
    every origin. P0, P1 and P2 keep the weekly default. A daily continuation
    may start at ``predict_delivery_start``; earlier origins are not refit.
    """

    def fit_one(batch: TrainingBatch) -> list[PriceHistoryModel]:
        model = factory()
        model.fit(batch)
        return [model]

    frames = walk_forward_shared(
        frame,
        fit_one,
        n_models=1,
        window=window,
        rolling_days=rolling_days,
        history_start=history_start,
        refit=refit,
        predict_delivery_start=predict_delivery_start,
        progress=progress,
        progress_label=progress_label,
    )
    return frames[0]


def walk_forward_shared(
    frame: pd.DataFrame,
    fit_models: Callable[[TrainingBatch], list[PriceHistoryModel]],
    *,
    n_models: int,
    window: str = "expanding",
    rolling_days: int | None = None,
    history_start: date = date(2020, 1, 1),
    refit: str = "weekly",
    predict_delivery_start: date | None = None,
    progress: Callable[[str], None] | None = None,
    progress_label: str = "walk-forward",
) -> list[pd.DataFrame]:
    """Refit once per origin and predict with every model returned by ``fit_models``.

    The models share that origin's training batch. Daily refits remain separate
    estimations; this only avoids rebuilding the same batch for each specification
    that uses it. ``predict_delivery_start`` is valid for daily refits, whose
    estimates do not depend on the previous origin's coefficients.
    """

    if refit not in {"weekly", "daily"}:
        raise ValueError("refit must be weekly or daily")
    if predict_delivery_start is not None and refit != "daily":
        raise ValueError("predict_delivery_start requires a daily refit")
    if n_models < 1:
        raise ValueError("n_models must be positive")
    if frame.empty:
        return [pd.DataFrame() for _ in range(n_models)]
    ordered = frame.sort_values(["origin_at_utc", "delivery_time_utc"]).reset_index(drop=True)
    clocks = _clock_index(ordered)
    issued: list[list[pd.DataFrame]] = [[] for _ in range(n_models)]
    fitted: list[PriceHistoryModel] | None = None
    fitted_week: tuple[int, int] | None = None
    refit_origin: datetime | None = None
    groups = list(ordered.groupby("origin_at_utc", sort=True))
    total = len(groups)
    for done, (origin_value, rows) in enumerate(groups, start=1):
        origin = as_utc(pd.Timestamp(origin_value).to_pydatetime())
        positions = rows.index.to_numpy()
        latest_delivery = int(clocks.ordinals[positions].max())
        if predict_delivery_start is not None and latest_delivery < predict_delivery_start.toordinal():
            continue
        decision_day = wall_time_in_copenhagen(origin).date()
        week = decision_day.isocalendar()
        week_key = (int(week.year), int(week.week))
        if progress is not None and (done == 1 or done == total or done % 14 == 0):
            progress(f"{progress_label}: origin {decision_day.isoformat()} ({done}/{total})")
        if fitted is None or refit == "daily" or week_key != fitted_week:
            training = ordered.iloc[_training_positions(clocks, origin, window, rolling_days, history_start)]
            fitted = fit_models(
                TrainingBatch(
                    features=training,
                    refit_origin_at_utc=origin,
                    label_availability_cutoff_utc=origin,
                )
            )
            if len(fitted) != n_models:
                raise ValueError("fit_models returned a different number of models than n_models")
            fitted_week = week_key
            refit_origin = origin
        assert fitted is not None
        features = rows.drop(columns=[column for column in TARGET_COLUMNS if column in rows.columns])
        for slot, model in enumerate(fitted):
            prediction = model.predict(features)
            issued[slot].append(
                _assemble(
                    rows,
                    prediction_point=prediction.point,
                    quantiles=prediction.quantiles,
                    model_id=prediction.model_id,
                    model_version=prediction.model_version,
                    produces_distribution=prediction.produces_distribution,
                    training_count=_training_count(model),
                    training_latest=_training_latest(model),
                    refit_origin=refit_origin,
                    feature_names=prediction.feature_names,
                    detail=prediction.detail,
                )
            )
    return [_concat(parts) for parts in issued]


class _ClockIndex:
    def __init__(
        self,
        label_ok: np.ndarray,
        label_ns: np.ndarray,
        target_ok: np.ndarray,
        ordinals: np.ndarray,
        delivery_ns: np.ndarray,
    ) -> None:
        self.label_ok = label_ok
        self.label_ns = label_ns
        self.target_ok = target_ok
        self.ordinals = ordinals
        self.delivery_ns = delivery_ns


def _clock_index(ordered: pd.DataFrame) -> _ClockIndex:
    label = pd.to_datetime(ordered["label_available_at_utc"], utc=True)
    label_ok = label.notna().to_numpy()
    label_ns = label.astype("int64").to_numpy(copy=True)
    label_ns[~label_ok] = np.iinfo(np.int64).max
    target = pd.to_numeric(ordered["target_price_eur"], errors="coerce")
    ordinals = np.array([_ordinal(value) for value in ordered["delivery_local_date"].tolist()], dtype=np.int64)
    delivery_ns = pd.to_datetime(ordered["delivery_time_utc"], utc=True).astype("int64").to_numpy()
    return _ClockIndex(label_ok, label_ns, target.notna().to_numpy(), ordinals, delivery_ns)


def _ordinal(value: object) -> int:
    if isinstance(value, date):
        return value.toordinal()
    return pd.Timestamp(value).date().toordinal()


def _training_positions(
    clocks: _ClockIndex,
    origin: datetime,
    window: str,
    rolling_days: int | None,
    history_start: date,
) -> np.ndarray:
    """Positions matching ``eligible_training_rows`` for this ordered frame."""

    if window not in {"expanding", "rolling"}:
        raise ValueError("window must be expanding or rolling")
    if window == "rolling" and (rolling_days is None or rolling_days < 1):
        raise ValueError("rolling_days must be a positive integer for a rolling window")
    origin_ns = pd.Timestamp(origin).value
    mask = clocks.label_ok & clocks.target_ok & (clocks.label_ns <= origin_ns)
    mask &= clocks.ordinals >= history_start.toordinal()
    if window == "rolling":
        assert rolling_days is not None
        earliest = pd.Timestamp(as_utc(origin) - timedelta(days=rolling_days)).value
        mask &= clocks.delivery_ns >= earliest
    return np.flatnonzero(mask)


def _concat(parts: list[pd.DataFrame]) -> pd.DataFrame:
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


def _assemble(
    rows: pd.DataFrame,
    *,
    prediction_point: pd.Series,
    quantiles: dict[float, pd.Series] | None,
    model_id: str,
    model_version: str,
    produces_distribution: bool,
    training_count: int,
    training_latest: datetime | None,
    refit_origin: datetime | None,
    feature_names: tuple[str, ...],
    detail: pd.DataFrame | None,
) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "model_id": model_id,
            "model_version": model_version,
            "produces_distribution": produces_distribution,
            "origin_at_utc": rows["origin_at_utc"].to_numpy(),
            "gate_closure_at_utc": rows["gate_closure_at_utc"].to_numpy(),
            "delivery_time_utc": rows["delivery_time_utc"].to_numpy(),
            "delivery_local_date": rows["delivery_local_date"].to_numpy(),
            "horizon_hours": rows["horizon_hours"].to_numpy(),
            "season": rows["season"].to_numpy(),
            "local_year": rows["local_year"].to_numpy(),
            "market_resolution": rows["market_resolution"].to_numpy(),
            "target_price_eur": pd.to_numeric(rows["target_price_eur"], errors="coerce").to_numpy(),
            "point": prediction_point.to_numpy(dtype=float),
            "training_label_count": training_count,
            "training_label_latest_delivery_utc": training_latest,
            "refit_origin_at_utc": refit_origin,
            "feature_names": ",".join(feature_names),
        }
    )
    out["period"] = [
        period_name(day) if isinstance(day, date) else period_name(pd.Timestamp(day).date())
        for day in rows["delivery_local_date"]
    ]
    for alpha, name in ((0.1, "q10"), (0.5, "q50"), (0.9, "q90")):
        if quantiles is None or alpha not in quantiles:
            out[name] = np.nan
        else:
            out[name] = quantiles[alpha].to_numpy(dtype=float)
    if detail is not None and "p0_cell" in detail.columns:
        out["p0_cell"] = detail["p0_cell"].to_numpy()
    else:
        out["p0_cell"] = None
    for column in (
        "origin_at_utc",
        "gate_closure_at_utc",
        "delivery_time_utc",
        "refit_origin_at_utc",
        "training_label_latest_delivery_utc",
    ):
        out[column] = pd.to_datetime(out[column], utc=True)
    return out


def _training_count(model: PriceHistoryModel) -> int:
    count = getattr(model, "_count", None)
    return int(count) if isinstance(count, int) else 0


def _training_latest(model: PriceHistoryModel) -> datetime | None:
    latest = getattr(model, "_latest", None)
    return latest if isinstance(latest, datetime) else None
