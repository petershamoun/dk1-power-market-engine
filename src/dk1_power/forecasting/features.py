"""Feature blocks for the price benchmarks.

The LEAR price block is the 96 occurrence-1 hourly prices on lag days 1, 2, 3
and 7. A later block, such as a neighbouring price or a weather forecast,
registers its own columns. Those columns stay missing unless their
availability timestamp is at or before the row's forecast origin.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from dk1_power.forecasting.asof import select_asof
from dk1_power.forecasting.origin import as_utc_exact, delivery_horizon
from dk1_power.forecasting.prices import (
    PRICE_DEFINITION_ID,
    PRICE_SERIES_ID,
    PRICE_UNIT,
    PriceBook,
)

LEAR_LAGS: tuple[int, ...] = (1, 2, 3, 7)
LEAR_HOURS: tuple[int, ...] = tuple(range(24))
# Monday–Saturday. Sunday is the intercept baseline, so the seven weekdays are identified.
WEEKDAY_COLUMNS: tuple[str, ...] = (
    "lear_wd_mon",
    "lear_wd_tue",
    "lear_wd_wed",
    "lear_wd_thu",
    "lear_wd_fri",
    "lear_wd_sat",
)


def lear_profile_column(lag_days: int, local_hour: int) -> str:
    """Column for occurrence 1 of ``local_hour`` on the delivery day ``lag_days`` earlier."""

    return f"lear_d{lag_days}_h{local_hour:02d}"


LEAR_PROFILE_COLUMNS: tuple[str, ...] = tuple(
    lear_profile_column(lag, hour) for lag in LEAR_LAGS for hour in LEAR_HOURS
)


@dataclass(frozen=True)
class ExogenousColumn:
    """One future feature, with the time at which it could have been known."""

    name: str
    values: pd.Series
    available_at_utc: pd.Series


class ForecastFeatureSet:
    """Price-history columns plus any exogenous columns registered later.

    Registering a name does not load weather or neighbouring prices. The
    benchmark leaves the exogenous list empty.
    """

    def __init__(self) -> None:
        self.exogenous: list[str] = []

    @property
    def price_columns(self) -> tuple[str, ...]:
        return LEAR_PROFILE_COLUMNS

    @property
    def calendar_columns(self) -> tuple[str, ...]:
        return WEEKDAY_COLUMNS

    def register_exogenous(self, name: str) -> None:
        reserved = (*self.price_columns, *self.calendar_columns, *self.exogenous)
        if name in reserved:
            raise ValueError(f"{name} is already a feature column")
        self.exogenous.append(name)

    def design_columns(self) -> tuple[str, ...]:
        return self.price_columns + self.calendar_columns + tuple(self.exogenous)


def mask_unavailable_exogenous(
    frame: pd.DataFrame,
    columns: tuple[ExogenousColumn, ...] | list[ExogenousColumn],
    *,
    origin_column: str = "origin_at_utc",
) -> pd.DataFrame:
    """Copy ``frame`` and blank exogenous values that were not yet available."""

    out = frame.copy()
    origin = pd.to_datetime(out[origin_column], utc=True)
    for column in columns:
        values = column.values.reindex(out.index)
        available = pd.to_datetime(column.available_at_utc.reindex(out.index), utc=True)
        eligible = available.notna() & (available.to_numpy() <= origin.to_numpy())
        out[column.name] = values.where(eligible)
    return out


def attach_lear_profiles(
    frame: pd.DataFrame,
    book: PriceBook,
    *,
    progress: Callable[[str], None] | None = None,
) -> pd.DataFrame:
    """Add the 96 LEAR price columns and the weekday indicators.

    Each lag hour is read with the same as-of rule as the other price features.
    A spring day has no local hour 2, so that column is missing. The second
    autumn occurrence is not written into the occurrence-1 column. Weekday
    indicators are calendar facts for the delivery day. Sunday is the baseline.
    """

    out = frame.copy()
    if out.empty:
        for name in (*LEAR_PROFILE_COLUMNS, *WEEKDAY_COLUMNS):
            out[name] = pd.Series(dtype=float)
        return out
    values = {name: np.full(len(out), np.nan) for name in LEAR_PROFILE_COLUMNS}
    groups: dict[date, list[int]] = defaultdict(list)
    for position, raw_day in enumerate(out["delivery_local_date"].tolist()):
        groups[_as_date(raw_day)].append(position)
    cache: dict[tuple[str, date], dict[tuple[int, int], float | None]] = {}
    total_days = len(groups)
    for done, (local_day, positions) in enumerate(groups.items(), start=1):
        if progress is not None and (done == 1 or done == total_days or done % 25 == 0):
            progress(f"features: LEAR profiles {done}/{total_days} delivery days")
        origin = as_utc_exact(_as_datetime(out["origin_at_utc"].iloc[positions[0]]))
        for lag in LEAR_LAGS:
            profile = _day_profile(book, local_day - timedelta(days=lag), origin, cache)
            for hour in LEAR_HOURS:
                price = profile.get((hour, 1))
                if price is None:
                    continue
                values[lear_profile_column(lag, hour)][positions] = price
    profiles = pd.DataFrame(values, index=out.index)
    weekdays = np.array([_as_date(value).weekday() for value in out["delivery_local_date"].tolist()], dtype=int)
    indicators = pd.DataFrame(
        {name: (weekdays == index).astype(float) for index, name in enumerate(WEEKDAY_COLUMNS)},
        index=out.index,
    )
    replaced = [name for name in (*LEAR_PROFILE_COLUMNS, *WEEKDAY_COLUMNS) if name in out.columns]
    if replaced:
        out = out.drop(columns=replaced)
    return pd.concat([out, profiles, indicators], axis=1)


def _day_profile(
    book: PriceBook,
    local_day: date,
    origin_at_utc: datetime,
    cache: dict[tuple[str, date], dict[tuple[int, int], float | None]],
) -> dict[tuple[int, int], float | None]:
    key = (origin_at_utc.isoformat(), local_day)
    cached = cache.get(key)
    if cached is not None:
        return cached
    profile: dict[tuple[int, int], float | None] = {}
    horizon = delivery_horizon(local_day)
    for slot in horizon.hourly:
        selected = select_asof(
            book.vintages_at(slot.delivery_time_utc),
            origin_at_utc=origin_at_utc,
            delivery_time_utc=slot.delivery_time_utc,
            series_id=PRICE_SERIES_ID,
            definition_id=PRICE_DEFINITION_ID,
            unit=PRICE_UNIT,
            track="reconstructed",
        )
        profile[(slot.local_hour, slot.local_hour_occurrence)] = selected.value
    cache[key] = profile
    return profile


def dst_profile_report(frame: pd.DataFrame) -> dict[str, object]:
    """Count rows whose LEAR profile is incomplete because a lag hour does not exist.

    A row is blocked only by the DST profile when every lag hour that exists is
    finite and at least one required hour does not exist on that lag day. Those
    rows are a coverage loss, not a model error.
    """

    rows = int(len(frame))
    if rows == 0:
        return {
            "rows": 0,
            "rows_with_dst_hole": 0,
            "rows_blocked_only_by_dst_profile": 0,
            "share_blocked_only_by_dst_profile": None,
        }
    existing_cache: dict[date, set[int]] = {}
    holes = 0
    blocked = 0
    dates = [_as_date(value) for value in frame["delivery_local_date"].tolist()]
    profile = {
        name: pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float)
        if name in frame.columns
        else np.full(rows, np.nan)
        for name in LEAR_PROFILE_COLUMNS
    }
    for position, local_day in enumerate(dates):
        dst_hole = False
        other_missing = False
        for lag in LEAR_LAGS:
            lag_day = local_day - timedelta(days=lag)
            existing = existing_cache.get(lag_day)
            if existing is None:
                existing = {
                    slot.local_hour for slot in delivery_horizon(lag_day).hourly if slot.local_hour_occurrence == 1
                }
                existing_cache[lag_day] = existing
            for hour in LEAR_HOURS:
                value = profile[lear_profile_column(lag, hour)][position]
                finite = np.isfinite(value)
                if hour not in existing:
                    if not finite:
                        dst_hole = True
                elif not finite:
                    other_missing = True
        if dst_hole:
            holes += 1
            if not other_missing:
                blocked += 1
    return {
        "rows": rows,
        "rows_with_dst_hole": holes,
        "rows_blocked_only_by_dst_profile": blocked,
        "share_blocked_only_by_dst_profile": float(blocked / rows),
    }


def _as_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.Timestamp(value).date()


def _as_datetime(value: object) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("forecast origins must be timezone-aware")
    return stamp.to_pydatetime()
