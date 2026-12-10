"""Reduce one stored GFS run to delivery-hour weather features.

The cell cube is discarded after the hour is reduced. Spatial means are
unweighted. A cell that is unavailable or physically suspicious does not
enter the mean and is not replaced with zero. Negative rounding residue is
kept in the raw mean. The positive-part radiation feature is a separate,
named transformation.
"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pyarrow as pa

from dk1_power.forecasting.calendar import calendar_feature_values
from dk1_power.forecasting.origin import as_utc, delivery_horizon
from dk1_power.physical_forecasting.diagnostics import (
    DIAGNOSTIC_FIELDS,
    WeatherTally,
    classify_grid,
    usable_mask,
)
from dk1_power.physical_forecasting.errors import PhysicalForecastError
from dk1_power.physical_forecasting.geography import MASK_NAMES, geographic_masks
from dk1_power.research.definitions import (
    OFFSHORE_COLUMNS,
    ONSHORE_COLUMNS,
    SOLAR_SIZE_COLUMNS,
    meteorological_season,
)
from dk1_power.weather_data.radiation import hourly_means
from dk1_power.weather_data.spec import RESOLUTION_DEGREES, latitude_axis, longitude_axis

MIN_USABLE_FRACTION = 0.80
CALM_SPEED_MS = 0.5
HDD_BASE_C = 17.0
CDD_BASE_C = 22.0
CUT_IN_MS = 3.0
RATED_MS = 12.0
CUT_OUT_MS = 25.0

CALENDAR_COLUMNS: tuple[str, ...] = (
    "sin_local_hour",
    "cos_local_hour",
    "sin_local_hour_2",
    "cos_local_hour_2",
    "sin_day_of_year",
    "cos_day_of_year",
    "sin_weekday",
    "cos_weekday",
    "is_public_holiday",
    "is_constitution_day",
    "is_daylight_time",
    "is_clock_change_day",
    "local_hour_occurrence",
)

_SPEEDS = (10, 80, 100)
_COMPONENT_FIELDS = tuple(f"wind_{axis}_{height}m" for height in _SPEEDS for axis in ("u", "v"))
_SCATTER_FIELDS = (
    *_COMPONENT_FIELDS,
    "temperature_2m",
    "pressure_surface",
    "downward_short_wave_radiation_flux_hourly",
    "total_cloud_cover_atmosphere",
)


def weather_feature_names() -> tuple[str, ...]:
    """Every spatial feature the reducer can emit. Models use a subset."""

    names: list[str] = []
    for mask in MASK_NAMES:
        for height in _SPEEDS:
            names.extend(
                (
                    f"{mask}_wind_speed_{height}m",
                    f"{mask}_wind_speed_{height}m_std",
                    f"{mask}_wind_speed_{height}m_cubed_mean",
                    f"{mask}_wind_dir_sin_{height}m",
                    f"{mask}_wind_dir_cos_{height}m",
                )
            )
        names.extend(
            (
                f"{mask}_temperature_2m",
                f"{mask}_hdd_17c",
                f"{mask}_cdd_22c",
                f"{mask}_pressure_surface",
                f"{mask}_shortwave_hourly",
                f"{mask}_shortwave_positive_part",
                f"{mask}_cloud_hourly",
            )
        )
    return tuple(names)


def representations_for(series_id: str) -> dict[str, tuple[str, ...]]:
    """Two pre-specified feature sets. 2024 may choose between them.

    ``regional`` is the unweighted mean of the whole grid. ``technology`` uses
    the North Sea mask for offshore wind, the land mask for onshore wind and
    solar, and both for the renewable total and for consumption. Neither set
    is a capacity weight.
    """

    calendar = CALENDAR_COLUMNS
    if series_id in OFFSHORE_COLUMNS or series_id == "offshore":
        return {
            "regional": _wind_block("region", 100) + calendar,
            "technology": _wind_block("north_sea", 100) + calendar,
        }
    if series_id in ONSHORE_COLUMNS or series_id == "onshore":
        return {
            "regional": _wind_block("region", 100) + calendar,
            "technology": _wind_block("land", 80) + calendar,
        }
    if series_id in SOLAR_SIZE_COLUMNS or series_id == "solar":
        return {
            "regional": _solar_block("region") + calendar,
            "technology": _solar_block("land") + calendar,
        }
    if series_id == "renewable":
        return {
            "regional": _wind_block("region", 100) + _solar_block("region") + calendar,
            "technology": _wind_block("north_sea", 100) + _wind_block("land", 80) + _solar_block("land") + calendar,
        }
    if series_id in {
        "grid_consumption_mwh",
        "gross_consumption_pre_break_mwh",
        "gross_consumption_post_break_mwh",
    }:
        return {
            "regional": _consumption_block("region") + calendar,
            "technology": _consumption_block("land") + ("north_sea_wind_speed_100m",) + calendar,
        }
    raise PhysicalForecastError(f"{series_id} has no pre-specified weather representation")


def reduce_run_table(
    table: pa.Table,
    *,
    init_time_utc: datetime,
    delivery_local_date: date,
    tally: WeatherTally | None = None,
) -> list[dict[str, object]]:
    """One delivery day of features. The table is not retained by this function."""

    init = as_utc(init_time_utc)
    horizon = delivery_horizon(delivery_local_date)
    grids = _scatter(table)
    cloud_hourly = hourly_means(grids["total_cloud_cover_atmosphere"])
    if tally is not None and grids["downward_short_wave_radiation_flux_hourly"].shape[0] > 0:
        tally.note_lead0_shortwave(grids["downward_short_wave_radiation_flux_hourly"][0])
    masks = geographic_masks()
    rows: list[dict[str, object]] = []
    for delivery in horizon.hourly:
        lead = _lead(init, delivery.delivery_time_utc)
        hourly_lead = None if lead is None else lead + 1
        fields = _hour_fields(grids, cloud_hourly, lead, hourly_lead)
        if tally is not None:
            tally.add_hour()
            for name in DIAGNOSTIC_FIELDS:
                tally.add_grid(name, fields[name])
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
        }
        row.update(calendar_feature_values(delivery, hour_count=horizon.hour_count, quarter_hour_regime=False))
        row.pop("is_quarter_hour_regime", None)
        row.update(_spatial_features(fields, masks))
        rows.append(row)
    return rows


def apply_weather_clock(rows: list[dict[str, object]], *, eligible_at: datetime, origin_at: datetime) -> None:
    """Blank weather features when the reconstructed clock is after the origin."""

    if as_utc(eligible_at) <= as_utc(origin_at):
        return
    names = set(weather_feature_names())
    for row in rows:
        for name in names:
            if name in row:
                row[name] = np.nan


def _is_speed_mean(name: str) -> bool:
    return (
        name.endswith("m")
        and "_wind_speed_" in name
        and "_std" not in name
        and "_cubed" not in name
        and "_above_" not in name
        and "_capped_" not in name
        and "_cut_out" not in name
    )


def power_curve_names(feature_names: tuple[str, ...]) -> tuple[str, ...]:
    """Names added by the physical rung. They are functions of mask-mean speed."""

    extra: list[str] = []
    for name in feature_names:
        if _is_speed_mean(name):
            extra.extend((f"{name}_above_cut_in", f"{name}_capped_rated", f"{name}_cut_out"))
        if name.endswith("_temperature_2m"):
            extra.append(f"{name}_squared")
    return tuple(extra)


def append_power_curve(frame_columns: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Return power-curve and temperature-square columns. Inputs are not clipped."""

    added: dict[str, np.ndarray] = {}
    for name, values in frame_columns.items():
        if _is_speed_mean(name):
            speed = np.asarray(values, dtype=np.float64)
            above = np.where(np.isfinite(speed), np.maximum(speed - CUT_IN_MS, 0.0), np.nan)
            capped = np.where(np.isfinite(speed), np.minimum(np.maximum(speed, 0.0), RATED_MS), np.nan)
            shut = np.where(np.isfinite(speed), (speed > CUT_OUT_MS).astype(np.float64), np.nan)
            added[f"{name}_above_cut_in"] = above
            added[f"{name}_capped_rated"] = capped
            added[f"{name}_cut_out"] = shut
        if name.endswith("_temperature_2m"):
            temperature = np.asarray(values, dtype=np.float64)
            added[f"{name}_squared"] = np.where(np.isfinite(temperature), temperature**2, np.nan)
    return added


def _wind_block(mask: str, height: int) -> tuple[str, ...]:
    return (
        f"{mask}_wind_speed_{height}m",
        f"{mask}_wind_speed_{height}m_std",
        f"{mask}_wind_speed_{height}m_cubed_mean",
        f"{mask}_wind_dir_sin_{height}m",
        f"{mask}_wind_dir_cos_{height}m",
    )


def _solar_block(mask: str) -> tuple[str, ...]:
    return (
        f"{mask}_shortwave_hourly",
        f"{mask}_shortwave_positive_part",
        f"{mask}_cloud_hourly",
        f"{mask}_temperature_2m",
    )


def _consumption_block(mask: str) -> tuple[str, ...]:
    return (
        f"{mask}_temperature_2m",
        f"{mask}_hdd_17c",
        f"{mask}_cdd_22c",
        f"{mask}_wind_speed_10m",
        f"{mask}_shortwave_hourly",
        f"{mask}_cloud_hourly",
    )


def _scatter(table: pa.Table) -> dict[str, np.ndarray]:
    latitude = latitude_axis()
    longitude = longitude_axis()
    leads = np.asarray(table.column("lead_hours").to_numpy(zero_copy_only=False), dtype=np.int64)
    if leads.size == 0:
        raise PhysicalForecastError("the weather snapshot has no rows")
    max_lead = int(leads.max())
    lat = np.asarray(table.column("latitude").to_numpy(zero_copy_only=False), dtype=np.float64)
    lon = np.asarray(table.column("longitude").to_numpy(zero_copy_only=False), dtype=np.float64)
    i = np.rint((latitude[0] - lat) / RESOLUTION_DEGREES).astype(np.int64)
    j = np.rint((lon - longitude[0]) / RESOLUTION_DEGREES).astype(np.int64)
    valid = (i >= 0) & (i < latitude.size) & (j >= 0) & (j < longitude.size)
    if not np.all(valid):
        raise PhysicalForecastError("the snapshot contains a cell outside the DK1 grid")
    if not np.allclose(latitude[i], lat, atol=1e-4) or not np.allclose(longitude[j], lon, atol=1e-4):
        raise PhysicalForecastError("the snapshot is not on the 0.25° DK1 grid")
    key = leads * (latitude.size * longitude.size) + i * longitude.size + j
    if np.unique(key).size != key.size:
        raise PhysicalForecastError("the snapshot repeats a lead and cell")
    grids: dict[str, np.ndarray] = {}
    for name in _SCATTER_FIELDS:
        if name not in table.column_names:
            raise PhysicalForecastError(f"the snapshot has no {name} column")
        values = np.asarray(table.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)
        grid = np.full((max_lead + 1, latitude.size, longitude.size), np.nan, dtype=np.float64)
        grid[leads, i, j] = values
        grids[name] = grid
    return grids


def _lead(init: datetime, instant: datetime) -> int | None:
    seconds = (as_utc(instant) - init).total_seconds()
    if seconds < 0 or seconds % 3600 != 0:
        return None
    return int(seconds // 3600)


def _hour_fields(
    grids: dict[str, np.ndarray],
    cloud_hourly: np.ndarray,
    lead: int | None,
    hourly_lead: int | None,
) -> dict[str, np.ndarray]:
    shape = grids["temperature_2m"].shape[1:]
    out: dict[str, np.ndarray] = {}
    for name in _COMPONENT_FIELDS + ("temperature_2m", "pressure_surface"):
        out[name] = _slice(grids[name], lead, shape)
    out["downward_short_wave_radiation_flux_hourly"] = _slice(
        grids["downward_short_wave_radiation_flux_hourly"], hourly_lead, shape
    )
    out["total_cloud_cover_atmosphere_hourly"] = _slice(cloud_hourly, hourly_lead, shape)
    return out


def _slice(grid: np.ndarray, lead: int | None, shape: tuple[int, ...]) -> np.ndarray:
    if lead is None or lead < 0 or lead >= grid.shape[0]:
        return np.full(shape, np.nan, dtype=np.float64)
    return np.asarray(grid[lead], dtype=np.float64)


def _spatial_features(fields: dict[str, np.ndarray], masks: dict[str, np.ndarray]) -> dict[str, float]:
    features: dict[str, float] = {}
    speeds = {height: _speed(fields[f"wind_u_{height}m"], fields[f"wind_v_{height}m"], height) for height in _SPEEDS}
    directions = {
        height: _direction(fields[f"wind_u_{height}m"], fields[f"wind_v_{height}m"], speeds[height][0])
        for height in _SPEEDS
    }
    for mask_name, mask in masks.items():
        for height in _SPEEDS:
            speed, usable = speeds[height]
            mean, std, cubed = _aggregate(speed, usable & mask, mask)
            features[f"{mask_name}_wind_speed_{height}m"] = mean
            features[f"{mask_name}_wind_speed_{height}m_std"] = std
            features[f"{mask_name}_wind_speed_{height}m_cubed_mean"] = cubed
            sin, cos = directions[height]
            features[f"{mask_name}_wind_dir_sin_{height}m"] = _circular_mean(sin, usable & mask, mask)
            features[f"{mask_name}_wind_dir_cos_{height}m"] = _circular_mean(cos, usable & mask, mask)
        temperature = fields["temperature_2m"]
        temp_usable = usable_mask(classify_grid("temperature_2m", temperature))
        features[f"{mask_name}_temperature_2m"] = _aggregate(temperature, temp_usable & mask, mask)[0]
        features[f"{mask_name}_hdd_17c"] = _mean_transform(temperature, temp_usable & mask, mask, _hdd)
        features[f"{mask_name}_cdd_22c"] = _mean_transform(temperature, temp_usable & mask, mask, _cdd)
        pressure = fields["pressure_surface"]
        pressure_usable = usable_mask(classify_grid("pressure_surface", pressure))
        features[f"{mask_name}_pressure_surface"] = _aggregate(pressure, pressure_usable & mask, mask)[0]
        shortwave = fields["downward_short_wave_radiation_flux_hourly"]
        short_usable = usable_mask(classify_grid("downward_short_wave_radiation_flux_hourly", shortwave))
        features[f"{mask_name}_shortwave_hourly"] = _aggregate(shortwave, short_usable & mask, mask)[0]
        features[f"{mask_name}_shortwave_positive_part"] = _mean_transform(
            shortwave, short_usable & mask, mask, lambda value: max(value, 0.0)
        )
        cloud = fields["total_cloud_cover_atmosphere_hourly"]
        cloud_usable = usable_mask(classify_grid("total_cloud_cover_atmosphere_hourly", cloud))
        features[f"{mask_name}_cloud_hourly"] = _aggregate(cloud, cloud_usable & mask, mask)[0]
    return features


def _speed(east: np.ndarray, north: np.ndarray, height: int) -> tuple[np.ndarray, np.ndarray]:
    east_ok = usable_mask(classify_grid(f"wind_u_{height}m", east))
    north_ok = usable_mask(classify_grid(f"wind_v_{height}m", north))
    usable = east_ok & north_ok
    speed = np.hypot(east, north)
    return np.where(usable, speed, np.nan), usable


def _direction(east: np.ndarray, north: np.ndarray, speed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    radians = np.arctan2(-east, -north)
    calm = ~np.isfinite(speed) | (speed < CALM_SPEED_MS)
    sine = np.where(calm, np.nan, np.sin(radians))
    cosine = np.where(calm, np.nan, np.cos(radians))
    return sine, cosine


def _aggregate(values: np.ndarray, chosen: np.ndarray, mask: np.ndarray) -> tuple[float, float, float]:
    required = int(np.sum(mask))
    got = int(np.sum(chosen))
    if required == 0 or got / required < MIN_USABLE_FRACTION:
        return (np.nan, np.nan, np.nan)
    sample = np.asarray(values, dtype=np.float64)[chosen]
    return (float(np.mean(sample)), float(np.std(sample)), float(np.mean(sample**3)))


def _circular_mean(component: np.ndarray, speed_usable: np.ndarray, mask: np.ndarray) -> float:
    finite = speed_usable & mask & np.isfinite(component)
    required = int(np.sum(mask))
    if required == 0 or int(np.sum(finite)) / required < MIN_USABLE_FRACTION:
        return np.nan
    return float(np.mean(component[finite]))


def _mean_transform(values: np.ndarray, chosen: np.ndarray, mask: np.ndarray, transform) -> float:  # noqa: ANN001
    required = int(np.sum(mask))
    if required == 0 or int(np.sum(chosen)) / required < MIN_USABLE_FRACTION:
        return np.nan
    sample = np.asarray(values, dtype=np.float64)[chosen]
    return float(np.mean([transform(float(value)) for value in sample]))


def _hdd(temperature: float) -> float:
    return max(HDD_BASE_C - temperature, 0.0)


def _cdd(temperature: float) -> float:
    return max(temperature - CDD_BASE_C, 0.0)
