"""Build the modelling frame one delivery day at a time.

Each regional snapshot is read, reduced to its delivery hours, and released.
The concatenated frame holds one row per delivery hour, not one row per cell.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa

from dk1_power.forecasting.calendar import calendar_feature_values
from dk1_power.forecasting.origin import as_utc, delivery_horizon
from dk1_power.physical_forecasting.diagnostics import WeatherTally
from dk1_power.physical_forecasting.errors import PhysicalForecastError
from dk1_power.physical_forecasting.feature_cache import load_cached_day, store_cached_day
from dk1_power.physical_forecasting.features import apply_weather_clock, reduce_run_table, weather_feature_names
from dk1_power.physical_forecasting.labels import read_settlement_hours, series_catalog
from dk1_power.research.definitions import meteorological_season
from dk1_power.weather_data.errors import ChecksumError
from dk1_power.weather_data.store import StoredRun, WeatherLayout, read_index, read_snapshot, verify_snapshot


def complete_runs_by_delivery(rows: list[StoredRun]) -> dict[date, StoredRun]:
    """Index complete runs by delivery date. The caller reads the index once."""

    found: dict[date, StoredRun] = {}
    for row in rows:
        if row.status != "complete":
            continue
        day = date.fromisoformat(row.delivery_local_date)
        if day in found:
            raise PhysicalForecastError(f"more than one stored forecast for {day.isoformat()}")
        found[day] = row
    return found


def estimation_smoke_dates(start: date, end: date) -> tuple[date, ...]:
    """Pre-specified smoke calendar. These dates were not chosen by forecast error.

    November and December 2023 supply training labels. February 2024 is the
    selection window. 20-22 January 2025 is a retrospective check after a
    February 2024 label can have passed the embargo. The two-day ingestion
    smoke remains ``max_days`` and does not use this calendar.
    """

    windows = (
        (date(2023, 11, 1), date(2023, 12, 31)),
        (date(2024, 2, 1), date(2024, 2, 29)),
        (date(2025, 1, 20), date(2025, 1, 22)),
    )
    selected: list[date] = []
    for first, last in windows:
        cursor = first
        while cursor <= last:
            if start <= cursor <= end:
                selected.append(cursor)
            cursor += timedelta(days=1)
    if not any(day.year < 2024 for day in selected):
        raise PhysicalForecastError("estimation smoke needs 2023 training days inside the requested window")
    if not any(day.year == 2024 for day in selected):
        raise PhysicalForecastError("estimation smoke needs 2024 selection days inside the requested window")
    if not any(day.year >= 2025 for day in selected):
        raise PhysicalForecastError("estimation smoke needs a 2025 retrospective day inside the requested window")
    return tuple(selected)


def delivery_dates(start: date, end: date) -> tuple[date, ...]:
    """Inclusive local delivery dates."""

    if end < start:
        raise PhysicalForecastError("end date is before the start date")
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def build_modelling_frame(
    layout: WeatherLayout,
    warehouse: Path,
    start: date,
    end: date,
    *,
    max_days: int | None = None,
    dates: tuple[date, ...] | None = None,
    cache_dir: Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[pd.DataFrame, WeatherTally]:
    """Weather features for the requested days, joined to settlement labels."""

    report = _progress if progress is None else progress
    if dates is None:
        dates = delivery_dates(start, end)
        if max_days is not None:
            if max_days < 1:
                raise PhysicalForecastError("max_days must be positive")
            dates = dates[:max_days]
    elif max_days is not None:
        raise PhysicalForecastError("max_days cannot be combined with an explicit date list")
    runs = complete_runs_by_delivery(read_index(layout))
    tally = WeatherTally()
    pieces: list[pd.DataFrame] = []
    started = time.perf_counter()
    for index, day in enumerate(dates, start=1):
        piece, cache_state = _one_day(layout, day, tally, runs.get(day), cache_dir)
        pieces.append(piece)
        report(
            f"day {index}/{len(dates)} delivery={day.isoformat()} rows={len(piece)} "
            f"cache={cache_state} elapsed_s={time.perf_counter() - started:.1f}"
        )
    weather = pd.concat(pieces, ignore_index=True)
    weather["delivery_time_utc"] = pd.to_datetime(weather["delivery_time_utc"], utc=True)
    start_utc = as_utc(weather["delivery_time_utc"].min().to_pydatetime())
    end_utc = as_utc(weather["delivery_time_utc"].max().to_pydatetime()) + timedelta(hours=1)
    labels = read_settlement_hours(warehouse, start_utc, end_utc)
    if labels.empty:
        merged = weather.copy()
        merged["label_available_at_utc"] = pd.NaT
        for spec in series_catalog():
            merged[spec["column"]] = np.nan
    else:
        merged = weather.merge(labels, on="delivery_time_utc", how="left")
    for column in ("origin_at_utc", "gate_closure_at_utc", "feature_available_at_utc", "label_available_at_utc"):
        if column in merged.columns:
            merged[column] = pd.to_datetime(merged[column], utc=True)
    return merged, tally


def reduce_stream(
    days: list[tuple[pa.Table, datetime, date, datetime]],
    tally: WeatherTally | None = None,
) -> pd.DataFrame:
    """Reduce an explicit sequence of snapshots. Used by tests and by the loader."""

    rows: list[dict[str, object]] = []
    for table, init_time, delivery_day, eligible_at in days:
        reduced = reduce_run_table(table, init_time_utc=init_time, delivery_local_date=delivery_day, tally=tally)
        origin = delivery_horizon(delivery_day).origin_at_utc
        apply_weather_clock(reduced, eligible_at=eligible_at, origin_at=origin)
        clock = as_utc(eligible_at) if as_utc(eligible_at) <= origin else pd.NaT
        for row in reduced:
            row["feature_available_at_utc"] = clock
            row["source_incomplete"] = False
        rows.extend(reduced)
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame["delivery_time_utc"] = pd.to_datetime(frame["delivery_time_utc"], utc=True)
        frame["feature_available_at_utc"] = pd.to_datetime(frame["feature_available_at_utc"], utc=True)
    return frame


def _one_day(
    layout: WeatherLayout,
    day: date,
    tally: WeatherTally,
    record: StoredRun | None,
    cache_dir: Path | None,
) -> tuple[pd.DataFrame, str]:
    if record is None:
        return _blank_day(day, weather_status="missing"), "missing"
    try:
        cached = None if cache_dir is None else load_cached_day(cache_dir, day, record, layout)
    except ChecksumError as exc:
        raise PhysicalForecastError(str(exc)) from exc
    if cached is not None:
        frame, day_tally = cached
        tally.add_tally(day_tally)
        return frame, "hit"
    try:
        verify_snapshot(layout, record)
        table = read_snapshot(Path(record.path))
    except ChecksumError as exc:
        raise PhysicalForecastError(str(exc)) from exc
    except OSError as exc:
        raise PhysicalForecastError(f"could not read {record.path}: {exc}") from exc
    init = _parse_time(record.init_time_utc)
    eligible = _parse_time(record.earliest_eligible_at_utc)
    origin = delivery_horizon(day).origin_at_utc
    day_tally = WeatherTally()
    try:
        rows = reduce_run_table(table, init_time_utc=init, delivery_local_date=day, tally=day_tally)
    finally:
        del table
    tally.add_tally(day_tally)
    if record.availability_track == "ex_post":
        eligible = origin + timedelta(days=1)
    apply_weather_clock(rows, eligible_at=eligible, origin_at=origin)
    for row in rows:
        row["feature_available_at_utc"] = eligible if as_utc(eligible) <= origin else pd.NaT
        row["weather_init_time_utc"] = record.init_time_utc
        row["weather_role"] = record.role
        row["weather_track"] = record.availability_track
        row["archive_snapshot_id"] = record.archive_snapshot_id
        row["source_incomplete"] = bool(record.source_incomplete)
        row["weather_status"] = "source_incomplete" if record.source_incomplete else "stored"
    frame = pd.DataFrame(rows)
    if cache_dir is not None:
        store_cached_day(cache_dir, day, record, frame, day_tally)
    return frame, "miss"


def _blank_day(day: date, *, weather_status: str) -> pd.DataFrame:
    horizon = delivery_horizon(day)
    names = weather_feature_names()
    rows = []
    for delivery in horizon.hourly:
        row: dict[str, object] = {
            "delivery_time_utc": delivery.delivery_time_utc,
            "delivery_local_date": delivery.local_date,
            "origin_at_utc": horizon.origin_at_utc,
            "gate_closure_at_utc": horizon.gate_closure_at_utc,
            "horizon_hours": delivery.horizon_hours,
            "local_hour": delivery.local_hour,
            "local_hour_occurrence": delivery.local_hour_occurrence,
            "weekday": delivery.local_date.weekday(),
            "month": delivery.local_date.month,
            "local_year": delivery.local_date.year,
            "season": meteorological_season(delivery.local_date.month),
            "feature_available_at_utc": pd.NaT,
            "source_incomplete": False,
            "weather_status": weather_status,
        }
        row.update(calendar_feature_values(delivery, hour_count=horizon.hour_count, quarter_hour_regime=False))
        row.pop("is_quarter_hour_regime", None)
        for name in names:
            row[name] = np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def _parse_time(value: str) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return as_utc(stamp.to_pydatetime())


def _progress(line: str) -> None:
    import sys

    print(line, file=sys.stderr, flush=True)
