"""Align DK1 and neighbour hourly EUR prices on UTC delivery instants.

Rows are not interpolated and a missing price is not written as zero.
Quarter-hour timestamps do not match an hourly key.
"""

from __future__ import annotations

import math
from datetime import datetime

import pandas as pd

from cross_market.topology import DK1_ZONE, PRICE_UNIT, ZONES
from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.forecasting.origin import as_utc
from dk1_power.research.definitions import meteorological_season
from market_data.plan import NEIGHBOUR_ZONES

REQUIRED_PRICE_COLUMNS = ("delivery_time_utc", "price_eur")


def coerce_hourly_frame(frame: pd.DataFrame, *, expected_area: str | None) -> pd.DataFrame:
    """Return timezone-aware UTC rows. Duplicate keys and a foreign unit fail."""

    missing = [name for name in REQUIRED_PRICE_COLUMNS if name not in frame.columns]
    if missing:
        raise ValueError(f"price frame needs {missing}")
    if "unit" in frame.columns:
        units = {str(item) for item in frame["unit"].dropna().unique()}
        if units - {PRICE_UNIT}:
            raise ValueError(f"cross-market prices must be {PRICE_UNIT}, found {sorted(units)}")
    out = frame.copy()
    out["delivery_time_utc"] = out["delivery_time_utc"].map(_as_utc_stamp)
    if "price_area" in out.columns and expected_area is not None:
        areas = {str(item) for item in out["price_area"].dropna().unique()}
        foreign = areas - {expected_area}
        if foreign:
            raise ValueError(f"expected price area {expected_area}, found {sorted(foreign)}")
    if expected_area is not None and "price_area" not in out.columns:
        out["price_area"] = expected_area
    keys = ["delivery_time_utc"] if expected_area is not None else ["delivery_time_utc", "price_area"]
    if "price_area" not in out.columns:
        raise ValueError("neighbour prices need price_area")
    duplicated = out.duplicated(keys, keep=False)
    if bool(duplicated.any()):
        raise ValueError("duplicate delivery timestamp and price area")
    return out


def ex_post_panel(dk1: pd.DataFrame, neighbours: pd.DataFrame) -> pd.DataFrame:
    """Wide realised hourly prices. This is description, not a forecast feature."""

    dk1_rows = coerce_hourly_frame(dk1, expected_area=DK1_ZONE)
    neighbour_rows = coerce_hourly_frame(neighbours, expected_area=None)
    unknown = set(neighbour_rows["price_area"].astype(str)) - set(NEIGHBOUR_ZONES)
    if unknown:
        raise ValueError(f"neighbour frame has zones outside the store: {sorted(unknown)}")
    wide = {DK1_ZONE: _series(dk1_rows)}
    for zone in NEIGHBOUR_ZONES:
        subset = neighbour_rows.loc[neighbour_rows["price_area"].astype(str) == zone]
        wide[zone] = _series(subset)
    panel = pd.DataFrame(wide)
    panel = panel.sort_index()
    if panel.index.has_duplicates:
        raise ValueError("panel has duplicate UTC hours")
    local = [wall_time_in_copenhagen(as_utc(stamp.to_pydatetime())) for stamp in panel.index]
    panel["local_date"] = [stamp.date() for stamp in local]
    panel["local_hour"] = [stamp.hour for stamp in local]
    panel["year"] = [stamp.year for stamp in local]
    panel["season"] = [meteorological_season(stamp.month) for stamp in local]
    panel["analysis_track"] = "ex_post"
    panel["price_unit"] = PRICE_UNIT
    return panel


def regular_utc_panel(panel: pd.DataFrame) -> pd.DataFrame:
    """Insert missing UTC hours as nulls. Does not fill those nulls."""

    if panel.empty:
        return panel
    start = panel.index.min()
    end = panel.index.max()
    index = pd.date_range(start, end, freq="h", tz="UTC")
    columns = [zone for zone in ZONES if zone in panel.columns]
    return panel.loc[:, columns].reindex(index)


def _series(frame: pd.DataFrame) -> pd.Series:
    if frame.empty:
        return pd.Series(dtype=float)
    values = frame["price_eur"].map(_finite_or_null)
    series = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(frame["delivery_time_utc"]))
    series = series[~series.index.duplicated(keep=False)]
    return series.sort_index()


def _finite_or_null(value: object) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except TypeError:
        pass
    number = float(value)  # type: ignore[arg-type]
    if not math.isfinite(number):
        return None
    return number


def _as_utc_stamp(value: object) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError("price timestamps must be timezone-aware UTC")
    return as_utc(stamp.to_pydatetime())
