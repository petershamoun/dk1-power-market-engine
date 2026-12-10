"""Pre-specified geographic masks for the 270-cell DK1 grid.

The split follows the 0.25° longitude columns. 8.00° E is the last column
west of the approximate Jutland North Sea coast. 8.25° E is the next column.
Every cell has weight one inside its mask. Nothing here is an installed
capacity, and nothing was chosen from 2025 or 2026 forecast scores.
"""

from __future__ import annotations

import numpy as np

from dk1_power.weather_data.spec import latitude_axis, longitude_axis

NORTH_SEA_LONGITUDE_MAX = 8.0
LAND_LONGITUDE_MIN = 8.25
MASK_NAMES: tuple[str, ...] = ("region", "north_sea", "land")


def geographic_masks() -> dict[str, np.ndarray]:
    """Boolean masks with shape (latitude, longitude). They partition the grid."""

    latitude = latitude_axis()
    longitude = longitude_axis()
    north_sea = np.broadcast_to(longitude <= NORTH_SEA_LONGITUDE_MAX + 1e-9, (latitude.size, longitude.size)).copy()
    land = np.broadcast_to(longitude >= LAND_LONGITUDE_MIN - 1e-9, (latitude.size, longitude.size)).copy()
    region = np.ones((latitude.size, longitude.size), dtype=bool)
    if np.any(north_sea & land):
        raise RuntimeError("north-sea and land masks overlap")
    if not np.array_equal(north_sea | land, region):
        raise RuntimeError("north-sea and land masks do not cover the DK1 grid")
    return {"region": region, "north_sea": north_sea, "land": land}
