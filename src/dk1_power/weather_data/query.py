"""Read a stored forecast run, a delivery day, one variable, or a sub-region.

Running-average fields are not lined up on settlement-hour starts. Hourly
shortwave is. The settlement hour that starts at ``T`` uses the hourly mean
whose interval also starts at ``T``.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa

from dk1_power.forecasting.origin import as_utc, delivery_horizon
from dk1_power.weather_data.errors import ChecksumError, WeatherError
from dk1_power.weather_data.spec import HOURLY_MEAN_VARIABLES, INSTANT_VARIABLES, RUNNING_AVERAGE_VARIABLES, UNITS
from dk1_power.weather_data.store import StoredRun, WeatherLayout, find_run, read_index, read_snapshot, verify_snapshot


def run_for_delivery(layout: WeatherLayout, delivery_local_date: date) -> StoredRun:
    key = delivery_local_date.isoformat()
    matches = [row for row in read_index(layout) if row.delivery_local_date == key and row.status == "complete"]
    if not matches:
        raise WeatherError(f"no stored forecast for {key}")
    if len(matches) > 1:
        raise WeatherError(f"more than one stored forecast for {key}")
    verify_snapshot(layout, matches[0])
    return matches[0]


def load_run_table(layout: WeatherLayout, init_time_utc: datetime) -> tuple[StoredRun, pa.Table]:
    record = find_run(layout, init_time_utc)
    if record is None:
        raise WeatherError(f"no stored run at {as_utc(init_time_utc).isoformat()}")
    verify_snapshot(layout, record)
    return record, read_snapshot(Path(record.path))


def load_delivery_table(layout: WeatherLayout, delivery_local_date: date) -> tuple[StoredRun, pa.Table]:
    record = run_for_delivery(layout, delivery_local_date)
    table = read_snapshot(Path(record.path))
    horizon = delivery_horizon(delivery_local_date)
    starts = {as_utc(row.delivery_time_utc) for row in horizon.hourly}
    # Keep the valid time at each hour start and the valid time at each hour
    # end, so both the instantaneous state and the hourly radiation interval
    # that ends one hour later are present.
    ends = {start + _one_hour() for start in starts}
    keep = starts | ends
    valid = table.column("valid_time_utc").to_pylist()
    mask = [as_utc(_as_datetime(value)) in keep for value in valid]
    return record, table.filter(pa.array(mask))


def series_on_delivery_hours(
    layout: WeatherLayout,
    delivery_local_date: date,
    variable: str,
    *,
    latitude: float | None = None,
    longitude: float | None = None,
) -> tuple[StoredRun, np.ndarray, np.ndarray]:
    """Values aligned to settlement-hour starts.

    Instantaneous variables use ``valid_time_utc``. Hourly shortwave uses
    ``shortwave_hourly_interval_start_utc``. Native running averages are refused.
    """

    if variable in RUNNING_AVERAGE_VARIABLES:
        raise WeatherError(
            f"{variable} is a running average. Read native_intervals, or request "
            "downward_short_wave_radiation_flux_hourly for one settlement hour."
        )
    if variable not in INSTANT_VARIABLES and variable not in HOURLY_MEAN_VARIABLES:
        raise WeatherError(f"unknown variable {variable}")
    record = run_for_delivery(layout, delivery_local_date)
    table = read_snapshot(Path(record.path))
    table = _clip_region(table, latitude, longitude)
    horizon = delivery_horizon(delivery_local_date)
    starts = [as_utc(row.delivery_time_utc) for row in horizon.hourly]
    if variable in HOURLY_MEAN_VARIABLES:
        stamps = [_as_datetime(value) for value in table.column("shortwave_hourly_interval_start_utc").to_pylist()]
    else:
        stamps = [_as_datetime(value) for value in table.column("valid_time_utc").to_pylist()]
    values = np.asarray(table.column(variable).to_numpy(zero_copy_only=False), dtype=np.float64)
    aligned = np.full(len(starts), np.nan, dtype=np.float64)
    by_time: dict[datetime, list[float]] = {}
    for stamp, value in zip(stamps, values, strict=True):
        if stamp is None:
            continue
        by_time.setdefault(as_utc(stamp), []).append(float(value))
    for index, start in enumerate(starts):
        found = by_time.get(start)
        if not found:
            continue
        finite = [item for item in found if np.isfinite(item)]
        if len(finite) == 1:
            aligned[index] = finite[0]
        elif len(finite) > 1:
            aligned[index] = float(np.mean(finite))
    return record, np.asarray(starts), aligned


def native_intervals(
    layout: WeatherLayout,
    delivery_local_date: date,
    variable: str,
) -> tuple[StoredRun, pa.Table]:
    """Native running-average rows whose window overlaps the delivery day."""

    if variable not in RUNNING_AVERAGE_VARIABLES:
        raise WeatherError(f"{variable} is not a running average")
    record, table = load_delivery_table(layout, delivery_local_date)
    start_name = (
        "shortwave_native_interval_start_utc"
        if variable.startswith("downward_short")
        else "cloud_native_interval_start_utc"
    )
    end_name = start_name.replace("_start_", "_end_")
    return record, table.select(["lead_hours", "valid_time_utc", start_name, end_name, variable])


def _clip_region(table: pa.Table, latitude: float | None, longitude: float | None) -> pa.Table:
    mask = np.ones(table.num_rows, dtype=bool)
    if latitude is not None:
        lat = np.asarray(table.column("latitude").to_numpy(zero_copy_only=False), dtype=np.float64)
        mask &= np.abs(lat - latitude) <= 0.125
    if longitude is not None:
        lon = np.asarray(table.column("longitude").to_numpy(zero_copy_only=False), dtype=np.float64)
        mask &= np.abs(lon - longitude) <= 0.125
    if not mask.any():
        raise WeatherError("no grid cell matches the requested coordinate")
    return table.filter(pa.array(mask))


def _as_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    raise ChecksumError(f"unexpected timestamp {value!r}")


def _one_hour():
    from datetime import timedelta

    return timedelta(hours=1)


def variable_unit(variable: str) -> str:
    try:
        return UNITS[variable]
    except KeyError as exc:
        raise WeatherError(f"unknown variable {variable}") from exc
