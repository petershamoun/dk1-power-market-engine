"""Chronological walk-forward for one physical series.

Refits fall on the first origin of each ISO week. Training labels are those
whose reconstructed settlement clock is at or before that origin. Random
splits are not implemented. A rolling window does not require three years.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.forecasting.origin import as_utc
from dk1_power.forecasting.periods import period_name
from dk1_power.physical_forecasting.models import PhysicalModel, TrainingBatch, eligible_labels

RESIDUAL_ROLE = {
    "specification": "development",
    "before_sample": "development",
    "hyperparameter_selection": "selection",
    "pseudo_out_of_sample": "retrospective_evaluation",
    "stress": "retrospective_evaluation",
    "prospective": "prospective",
}

# First delivery day of the operational GFS archive used here.
HISTORY_START = date(2021, 5, 2)


def eligible_training_rows(
    frame: pd.DataFrame,
    *,
    refit_origin_at_utc: datetime,
    window: str = "expanding",
    rolling_days: int | None = None,
    history_start: date = HISTORY_START,
) -> pd.DataFrame:
    """Settlement labels available at the refit, on or after ``history_start``."""

    if window not in {"expanding", "rolling"}:
        raise ValueError("window must be expanding or rolling")
    if window == "rolling" and (rolling_days is None or rolling_days < 1):
        raise ValueError("rolling_days must be a positive integer for a rolling window")
    history = eligible_labels(frame, refit_origin_at_utc)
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
    factory: Callable[[], PhysicalModel],
    *,
    window: str = "expanding",
    rolling_days: int | None = None,
    history_start: date = HISTORY_START,
) -> pd.DataFrame:
    """Issue one forecast per row. The prediction frame does not contain the target."""

    if frame.empty:
        return pd.DataFrame()
    ordered = frame.sort_values(["origin_at_utc", "delivery_time_utc"]).reset_index(drop=True)
    issued: list[pd.DataFrame] = []
    fitted: PhysicalModel | None = None
    fitted_week: tuple[int, int] | None = None
    training_count = 0
    training_latest: datetime | None = None
    training_available: datetime | None = None
    refit_origin: datetime | None = None
    model_id = ""
    model_version = ""
    feature_names: tuple[str, ...] = ()
    for origin_value, rows in ordered.groupby("origin_at_utc", sort=True):
        origin = as_utc(pd.Timestamp(origin_value).to_pydatetime())
        decision_day = wall_time_in_copenhagen(origin).date()
        week = decision_day.isocalendar()
        week_key = (int(week.year), int(week.week))
        if fitted is None or week_key != fitted_week:
            model = factory()
            training = eligible_training_rows(
                ordered,
                refit_origin_at_utc=origin,
                window=window,
                rolling_days=rolling_days,
                history_start=history_start,
            )
            model.fit(
                TrainingBatch(
                    features=training,
                    refit_origin_at_utc=origin,
                    label_availability_cutoff_utc=origin,
                )
            )
            fitted = model
            fitted_week = week_key
            training_count = int(getattr(model, "_count", 0))
            latest = getattr(model, "_latest", None)
            training_latest = latest if isinstance(latest, datetime) else None
            available = getattr(model, "_available_through", None)
            training_available = available if isinstance(available, datetime) else None
            refit_origin = origin
            model_id = model.model_id
            model_version = model.model_version
            feature_names = model.feature_names
        assert fitted is not None
        features = rows.drop(columns=["target_mwh"])
        prediction = fitted.predict(features)
        issued.append(
            _assemble(
                rows,
                point=prediction.point,
                model_id=model_id,
                model_version=model_version,
                training_count=training_count,
                training_latest=training_latest,
                training_available=training_available,
                refit_origin=refit_origin,
                feature_names=feature_names,
            )
        )
    if not issued:
        return pd.DataFrame()
    return pd.concat(issued, ignore_index=True)


def attach_persistence(frame: pd.DataFrame) -> pd.DataFrame:
    """Same local clock from the latest label that is eligible at this origin.

    The search does not use a label whose embargo is still in the future, and
    it does not use the target hour itself.
    """

    if frame.empty:
        out = frame.copy()
        out["persistence_mwh"] = np.nan
        return out
    out = frame.copy()
    values = np.full(len(out), np.nan)
    delivery = pd.to_datetime(out["delivery_time_utc"], utc=True).astype("int64").to_numpy()
    available = pd.to_datetime(out["label_available_at_utc"], utc=True).astype("int64").to_numpy()
    origin = pd.to_datetime(out["origin_at_utc"], utc=True).astype("int64").to_numpy()
    target = pd.to_numeric(out["target_mwh"], errors="coerce").to_numpy(dtype=float)
    hour = out["local_hour"].to_numpy(dtype=int)
    occurrence = out["local_hour_occurrence"].to_numpy(dtype=int)
    order = np.lexsort((delivery, occurrence, hour))
    start = 0
    while start < len(order):
        stop = start + 1
        while (
            stop < len(order)
            and hour[order[stop]] == hour[order[start]]
            and occurrence[order[stop]] == occurrence[order[start]]
        ):
            stop += 1
        group = order[start:stop]
        group_delivery = delivery[group]
        group_available = available[group]
        group_origin = origin[group]
        group_target = target[group]
        for index in range(len(group)):
            eligible = np.isfinite(group_target[:index]) & (group_available[:index] <= group_origin[index])
            if eligible.any() and group_delivery[index] > group_delivery[:index][eligible].max():
                chosen = np.where(eligible)[0][-1]
                values[group[index]] = group_target[chosen]
        start = stop
    out["persistence_mwh"] = values
    return out


def _assemble(
    rows: pd.DataFrame,
    *,
    point: pd.Series,
    model_id: str,
    model_version: str,
    training_count: int,
    training_latest: datetime | None,
    training_available: datetime | None,
    refit_origin: datetime | None,
    feature_names: tuple[str, ...],
) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "forecast_id": f"{model_id}:{rows['definition_id'].iloc[0]}:{rows['series_id'].iloc[0]}",
            "model_id": model_id,
            "model_version": model_version,
            "series_id": rows["series_id"].to_numpy(),
            "definition_id": rows["definition_id"].to_numpy(),
            "node_level": rows["node_level"].to_numpy(),
            "origin_at_utc": rows["origin_at_utc"].to_numpy(),
            "gate_closure_at_utc": rows["gate_closure_at_utc"].to_numpy(),
            "delivery_time_utc": rows["delivery_time_utc"].to_numpy(),
            "delivery_local_date": rows["delivery_local_date"].to_numpy(),
            "horizon_hours": rows["horizon_hours"].to_numpy(),
            "local_hour": rows["local_hour"].to_numpy(),
            "season": rows["season"].to_numpy(),
            "local_year": rows["local_year"].to_numpy(),
            "target_mwh": pd.to_numeric(rows["target_mwh"], errors="coerce").to_numpy(),
            "point_mwh": point.to_numpy(dtype=float),
            "training_label_count": training_count,
            "training_label_latest_delivery_utc": training_latest,
            "training_label_available_through_utc": training_available,
            "refit_origin_at_utc": refit_origin,
            "feature_names": ",".join(feature_names),
        }
    )
    out["label_available_at_utc"] = pd.to_datetime(rows["label_available_at_utc"], utc=True).to_numpy()
    out["period"] = [
        period_name(day) if isinstance(day, date) else period_name(pd.Timestamp(day).date())
        for day in rows["delivery_local_date"]
    ]
    out["residual_role"] = out["period"].map(RESIDUAL_ROLE)
    out["residual_mwh"] = out["target_mwh"] - out["point_mwh"]
    residual = pd.to_numeric(out["residual_mwh"], errors="coerce").to_numpy(dtype=float)
    finite_residual = np.isfinite(residual)
    out["residual_available_at_utc"] = out["label_available_at_utc"].where(finite_residual)
    for column in (
        "origin_at_utc",
        "gate_closure_at_utc",
        "delivery_time_utc",
        "refit_origin_at_utc",
        "training_label_latest_delivery_utc",
        "training_label_available_through_utc",
        "label_available_at_utc",
        "residual_available_at_utc",
    ):
        out[column] = pd.to_datetime(out[column], utc=True)
    return out
