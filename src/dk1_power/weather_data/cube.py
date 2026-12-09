"""In-memory regional cube and derived wind speed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np

from dk1_power.forecasting.origin import as_utc
from dk1_power.weather_data.errors import GridError, MissingVariableError
from dk1_power.weather_data.radiation import hourly_means
from dk1_power.weather_data.spec import (
    NATIVE_VARIABLES,
    latitude_axis,
    longitude_axis,
)


@dataclass(frozen=True)
class RegionalCube:
    """One initialisation on the DK1 grid. Lead is axis 0."""

    init_time_utc: datetime
    lead_hours: tuple[int, ...]
    latitude: np.ndarray
    longitude: np.ndarray
    native: dict[str, np.ndarray]

    def valid_time(self, lead_hours: int) -> datetime:
        return as_utc(self.init_time_utc) + _hours(lead_hours)

    def hourly_shortwave(self) -> np.ndarray:
        native = self.native["downward_short_wave_radiation_flux_surface"]
        return hourly_means(native)

    def wind_speed(self, metres: int) -> np.ndarray:
        east = self.native[f"wind_u_{metres}m"]
        north = self.native[f"wind_v_{metres}m"]
        speed = np.hypot(east, north)
        missing = ~np.isfinite(east) | ~np.isfinite(north)
        return np.where(missing, np.nan, speed)


def _hours(lead_hours: int):
    from datetime import timedelta

    return timedelta(hours=lead_hours)


def assert_regional_grid(latitude: np.ndarray, longitude: np.ndarray) -> None:
    expected_lat = latitude_axis()
    expected_lon = longitude_axis()
    if latitude.shape != expected_lat.shape or longitude.shape != expected_lon.shape:
        raise GridError(f"grid shape {(latitude.size, longitude.size)} is not {(expected_lat.size, expected_lon.size)}")
    if not np.allclose(latitude, expected_lat, atol=1e-4) or not np.allclose(longitude, expected_lon, atol=1e-4):
        raise GridError("coordinates are not the 54.50–58.00 N, 7.50–11.75 E grid")


def cube_from_native(
    *,
    init_time_utc: datetime,
    lead_hours: tuple[int, ...],
    latitude: np.ndarray,
    longitude: np.ndarray,
    native: dict[str, np.ndarray],
) -> RegionalCube:
    assert_regional_grid(latitude, longitude)
    missing = [name for name in NATIVE_VARIABLES if name not in native]
    if missing:
        raise MissingVariableError("archive response is missing " + ", ".join(missing))
    leads = len(lead_hours)
    cells = (leads, latitude.size, longitude.size)
    checked: dict[str, np.ndarray] = {}
    for name in NATIVE_VARIABLES:
        values = np.asarray(native[name], dtype=np.float64)
        if values.shape != cells:
            raise GridError(f"{name} has shape {values.shape}, expected {cells}")
        checked[name] = values
    return RegionalCube(
        init_time_utc=as_utc(init_time_utc),
        lead_hours=tuple(lead_hours),
        latitude=np.asarray(latitude, dtype=np.float64),
        longitude=np.asarray(longitude, dtype=np.float64),
        native=checked,
    )
