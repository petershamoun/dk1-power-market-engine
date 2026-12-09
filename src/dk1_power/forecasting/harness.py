"""Chronological walk-forward fitting.

An expanding window is the default. A rolling window is optional and uses
whatever eligible history exists: a short verified sample is not rejected for
being shorter than three years. Refits occur on the first origin of each ISO
week. Random splits are not implemented.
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
) -> pd.DataFrame:
    """Issue one forecast per row, refitting weekly on eligible labels only."""

    if frame.empty:
        return pd.DataFrame()
    ordered = frame.sort_values(["origin_at_utc", "delivery_time_utc"]).reset_index(drop=True)
    issued: list[pd.DataFrame] = []
    fitted: PriceHistoryModel | None = None
    fitted_week: tuple[int, int] | None = None
    training_count = 0
    training_latest: datetime | None = None
    refit_origin: datetime | None = None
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
            training_count = _training_count(model)
            training_latest = _training_latest(model)
            refit_origin = origin
        assert fitted is not None
        features = rows.drop(columns=[column for column in TARGET_COLUMNS if column in rows.columns])
        prediction = fitted.predict(features)
        issued.append(
            _assemble(
                rows,
                prediction_point=prediction.point,
                quantiles=prediction.quantiles,
                model_id=prediction.model_id,
                model_version=prediction.model_version,
                produces_distribution=prediction.produces_distribution,
                training_count=training_count,
                training_latest=training_latest,
                refit_origin=refit_origin,
                feature_names=prediction.feature_names,
                detail=prediction.detail,
            )
        )
    if not issued:
        return pd.DataFrame()
    return pd.concat(issued, ignore_index=True)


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
