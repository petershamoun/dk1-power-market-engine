"""Variable-level and grid-cell completeness before any model is fit.

A missing archive value stays missing. A physically impossible value is
suspicious and is left out of the spatial mean. A small negative radiation or
cloud value is rounding residue and is kept. An exact zero inside the
physical range is a real zero, not a substitute for either of those.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from dk1_power.weather_data.spec import latitude_axis, longitude_axis

CLASSES: tuple[str, ...] = (
    "unavailable",
    "suspicious",
    "negative_rounding_residue",
    "genuine_zero",
    "finite",
)
USABLE_CLASSES = frozenset({"finite", "genuine_zero", "negative_rounding_residue"})

# Pre-specified physical screens for the DK1 box. They are not estimated from
# 2025 or 2026 forecast errors.
WIND_COMPONENT_ABS_MAX_MS = 80.0
TEMPERATURE_MIN_C = -45.0
TEMPERATURE_MAX_C = 45.0
PRESSURE_MIN_PA = 90_000.0
PRESSURE_MAX_PA = 105_000.0
SHORTWAVE_RESIDUE_FLOOR_WM2 = -5.0
SHORTWAVE_MAX_WM2 = 1_400.0
CLOUD_RESIDUE_FLOOR_PERCENT = -1.0
CLOUD_MAX_PERCENT = 100.0


@dataclass(frozen=True)
class FieldRule:
    """Bounds for one modelled weather field."""

    low: float | None = None
    high: float | None = None
    abs_max: float | None = None
    residue_low: float | None = None


RULES: dict[str, FieldRule] = {
    "wind_u_10m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_v_10m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_u_80m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_v_80m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_u_100m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_v_100m": FieldRule(abs_max=WIND_COMPONENT_ABS_MAX_MS),
    "wind_speed_10m": FieldRule(low=0.0, high=WIND_COMPONENT_ABS_MAX_MS),
    "wind_speed_80m": FieldRule(low=0.0, high=WIND_COMPONENT_ABS_MAX_MS),
    "wind_speed_100m": FieldRule(low=0.0, high=WIND_COMPONENT_ABS_MAX_MS),
    "temperature_2m": FieldRule(low=TEMPERATURE_MIN_C, high=TEMPERATURE_MAX_C),
    "pressure_surface": FieldRule(low=PRESSURE_MIN_PA, high=PRESSURE_MAX_PA),
    "downward_short_wave_radiation_flux_hourly": FieldRule(
        residue_low=SHORTWAVE_RESIDUE_FLOOR_WM2,
        high=SHORTWAVE_MAX_WM2,
    ),
    "total_cloud_cover_atmosphere_hourly": FieldRule(
        residue_low=CLOUD_RESIDUE_FLOOR_PERCENT,
        high=CLOUD_MAX_PERCENT,
    ),
}

DIAGNOSTIC_FIELDS: tuple[str, ...] = (
    "wind_u_10m",
    "wind_v_10m",
    "wind_u_80m",
    "wind_v_80m",
    "wind_u_100m",
    "wind_v_100m",
    "temperature_2m",
    "pressure_surface",
    "downward_short_wave_radiation_flux_hourly",
    "total_cloud_cover_atmosphere_hourly",
)


def classify_value(field: str, value: object) -> str:
    """Classify one observation. The numeric value is not rewritten."""

    rule = RULES[field]
    if isinstance(value, bool) or value is None:
        return "unavailable"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "unavailable"
    if not np.isfinite(number):
        return "unavailable"
    if number == 0.0:
        return "genuine_zero" if _inside(rule, 0.0) else "suspicious"
    if rule.residue_low is not None and rule.residue_low <= number < 0.0:
        return "negative_rounding_residue"
    if not _inside(rule, number):
        return "suspicious"
    return "finite"


def classify_grid(field: str, values: np.ndarray) -> np.ndarray:
    """Classify a grid of one field. The result is a string array."""

    rule = RULES[field]
    number = np.asarray(values, dtype=np.float64)
    finite = np.isfinite(number)
    ok = np.ones(number.shape, dtype=bool)
    if rule.abs_max is not None:
        ok &= np.abs(number) <= rule.abs_max
    if rule.low is not None:
        ok &= number >= rule.low
    if rule.high is not None:
        ok &= number <= rule.high
    if rule.residue_low is not None:
        ok &= number >= rule.residue_low
    labels = np.full(number.shape, "finite", dtype=object)
    labels[~finite] = "unavailable"
    zero = finite & (number == 0.0)
    labels[zero & ok] = "genuine_zero"
    labels[zero & ~ok] = "suspicious"
    if rule.residue_low is not None:
        residue = finite & (number >= rule.residue_low) & (number < 0.0)
        labels[residue] = "negative_rounding_residue"
    labels[finite & ~ok & ~zero] = "suspicious"
    return labels


def usable_mask(labels: np.ndarray) -> np.ndarray:
    """True where the value may enter a spatial mean."""

    return np.isin(labels, list(USABLE_CLASSES))


class WeatherTally:
    """Running counts. Cell values are not retained."""

    def __init__(self) -> None:
        shape = (latitude_axis().size, longitude_axis().size)
        self.counts: dict[str, dict[str, np.ndarray]] = {
            field: {kind: np.zeros(shape, dtype=np.int64) for kind in CLASSES} for field in DIAGNOSTIC_FIELDS
        }
        self.delivery_hours = 0
        self.lead0_shortwave_cells = 0
        self.lead0_shortwave_unavailable = 0

    def add_grid(self, field: str, values: np.ndarray) -> None:
        labels = classify_grid(field, values)
        for kind in CLASSES:
            self.counts[field][kind] += labels == kind

    def add_hour(self) -> None:
        self.delivery_hours += 1

    def add_tally(self, other: WeatherTally) -> None:
        """Add another day's counts. Cell values are still not retained."""

        for field in DIAGNOSTIC_FIELDS:
            for kind in CLASSES:
                self.counts[field][kind] += other.counts[field][kind]
        self.delivery_hours += other.delivery_hours
        self.lead0_shortwave_cells += other.lead0_shortwave_cells
        self.lead0_shortwave_unavailable += other.lead0_shortwave_unavailable

    def save_counts(self, path: Path) -> None:
        """Write this tally's counts. The file is a cache of counts, not of cell values."""

        payload = {f"{field}__{kind}": self.counts[field][kind] for field in DIAGNOSTIC_FIELDS for kind in CLASSES}
        payload["meta"] = np.array(
            [self.delivery_hours, self.lead0_shortwave_cells, self.lead0_shortwave_unavailable],
            dtype=np.int64,
        )
        np.savez_compressed(path, **payload)

    @classmethod
    def load_counts(cls, path: Path) -> WeatherTally:
        """Read counts saved by ``save_counts``. Arrays are copied out of the archive."""

        tally = cls()
        with np.load(path) as stored:
            for field in DIAGNOSTIC_FIELDS:
                for kind in CLASSES:
                    tally.counts[field][kind] = np.array(stored[f"{field}__{kind}"], dtype=np.int64)
            meta = np.array(stored["meta"], dtype=np.int64)
        tally.delivery_hours = int(meta[0])
        tally.lead0_shortwave_cells = int(meta[1])
        tally.lead0_shortwave_unavailable = int(meta[2])
        return tally

    def note_lead0_shortwave(self, values: np.ndarray) -> None:
        """Lead 0 of the native running average has no window. It stays unavailable."""

        flat = np.asarray(values, dtype=np.float64).reshape(-1)
        self.lead0_shortwave_cells += int(flat.size)
        self.lead0_shortwave_unavailable += int(np.sum(~np.isfinite(flat)))

    def variable_table(self) -> pd.DataFrame:
        rows = []
        for field, counts in self.counts.items():
            row: dict[str, object] = {"field": field}
            total = 0
            for kind in CLASSES:
                count = int(counts[kind].sum())
                row[kind] = count
                total += count
            usable = sum(int(row[kind]) for kind in USABLE_CLASSES)
            row["cells"] = total
            row["usable_fraction"] = None if total == 0 else usable / total
            rows.append(row)
        rows.append(
            {
                "field": "lead0_native_shortwave",
                "unavailable": self.lead0_shortwave_unavailable,
                "suspicious": 0,
                "negative_rounding_residue": 0,
                "genuine_zero": 0,
                "finite": 0,
                "cells": self.lead0_shortwave_cells,
                "usable_fraction": None,
            }
        )
        return pd.DataFrame(rows)

    def cell_table(self) -> pd.DataFrame:
        latitude = latitude_axis()
        longitude = longitude_axis()
        rows: list[dict[str, object]] = []
        for field, counts in self.counts.items():
            for i, lat in enumerate(latitude):
                for j, lon in enumerate(longitude):
                    row = {
                        "field": field,
                        "latitude": float(lat),
                        "longitude": float(lon),
                    }
                    for kind in CLASSES:
                        row[kind] = int(counts[kind][i, j])
                    rows.append(row)
        return pd.DataFrame(rows)


def _inside(rule: FieldRule, number: float) -> bool:
    if rule.abs_max is not None and abs(number) > rule.abs_max:
        return False
    if rule.low is not None and number < rule.low:
        return False
    if rule.high is not None and number > rule.high:
        return False
    if rule.residue_low is not None and number < rule.residue_low:
        return False
    return True
