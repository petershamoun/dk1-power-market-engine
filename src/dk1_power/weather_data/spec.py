"""Regional GFS specification for DK1.

The delivery window and the grid are the ones measured against the
dynamical.org ``noaa-gfs-forecast`` archive. Coordinates are inclusive.
"""

from __future__ import annotations

from datetime import date

import numpy as np

DATASET_ID = "noaa-gfs-forecast"
# Delivery dates are inclusive. The first 00:00 UTC cycle in the archive is
# 1 May 2021, which is D-1 for 2 May 2021.
HISTORICAL_START = date(2021, 5, 2)
HISTORICAL_END = date(2026, 12, 7)

LATITUDE_MAX = 58.0
LATITUDE_MIN = 54.5
LONGITUDE_MIN = 7.5
LONGITUDE_MAX = 11.75
RESOLUTION_DEGREES = 0.25
GRID_CELLS = 270

PRIMARY_LEAD_HOURS = tuple(range(0, 49))
# 12:00 UTC on D-2 reaches the end of an autumn delivery day at lead 59.
# Lead 60 keeps the next radiation boundary inside the extracted cube.
FALLBACK_LEAD_HOURS = tuple(range(0, 61))

# Wire-byte estimate from the December 2026 DK1 tile reads: about 21.4 MB
# for ten variables and one 105-hour chunk. The planner uses the ceiling.
ESTIMATED_BYTES_PER_RUN = 22_000_000

NATIVE_VARIABLES: tuple[str, ...] = (
    "wind_u_10m",
    "wind_v_10m",
    "wind_u_80m",
    "wind_v_80m",
    "wind_u_100m",
    "wind_v_100m",
    "temperature_2m",
    "pressure_surface",
    "downward_short_wave_radiation_flux_surface",
    "total_cloud_cover_atmosphere",
)

INSTANT_VARIABLES = frozenset(
    {
        "wind_u_10m",
        "wind_v_10m",
        "wind_u_80m",
        "wind_v_80m",
        "wind_u_100m",
        "wind_v_100m",
        "temperature_2m",
        "pressure_surface",
        "wind_speed_10m",
        "wind_speed_80m",
        "wind_speed_100m",
    }
)
RUNNING_AVERAGE_VARIABLES = frozenset(
    {
        "downward_short_wave_radiation_flux_surface",
        "total_cloud_cover_atmosphere",
    }
)
HOURLY_MEAN_VARIABLES = frozenset({"downward_short_wave_radiation_flux_hourly"})

UNITS: dict[str, str] = {
    "wind_u_10m": "m s-1",
    "wind_v_10m": "m s-1",
    "wind_u_80m": "m s-1",
    "wind_v_80m": "m s-1",
    "wind_u_100m": "m s-1",
    "wind_v_100m": "m s-1",
    "wind_speed_10m": "m s-1",
    "wind_speed_80m": "m s-1",
    "wind_speed_100m": "m s-1",
    "temperature_2m": "degree_Celsius",
    "pressure_surface": "Pa",
    "downward_short_wave_radiation_flux_surface": "W m-2",
    "downward_short_wave_radiation_flux_hourly": "W m-2",
    "total_cloud_cover_atmosphere": "percent",
}

# Dynamical.org validation report, generation start 2026-08-15, rechecked
# 2026-08-18. Scattered forecast hours are missing because NOAA byte-index
# offsets do not match the GRIB files. The hours are not interpolated.
KNOWN_INCOMPLETE_INITS_UTC: frozenset[str] = frozenset(
    {
        "2022-11-29T12:00:00+00:00",
        "2022-11-29T18:00:00+00:00",
        "2022-11-30T00:00:00+00:00",
        "2022-11-30T06:00:00+00:00",
    }
)


def latitude_axis() -> np.ndarray:
    """North-to-south 0.25° axis, inclusive."""

    values = np.arange(LATITUDE_MAX, LATITUDE_MIN - 1e-9, -RESOLUTION_DEGREES, dtype=np.float64)
    if values.size != 15:
        raise RuntimeError(f"latitude axis has {values.size} points")
    return values


def longitude_axis() -> np.ndarray:
    """Eastward 0.25° axis, inclusive."""

    values = np.arange(LONGITUDE_MIN, LONGITUDE_MAX + 1e-9, RESOLUTION_DEGREES, dtype=np.float64)
    if values.size != 18:
        raise RuntimeError(f"longitude axis has {values.size} points")
    return values


def expected_grid_size() -> int:
    count = int(latitude_axis().size * longitude_axis().size)
    if count != GRID_CELLS:
        raise RuntimeError(f"grid cell count is {count}, not {GRID_CELLS}")
    return count
