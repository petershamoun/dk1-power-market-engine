"""Settlement targets for the renewable hierarchy and for consumption.

A hierarchy hour is kept only when all seven bottom series are finite. The
aggregates are the strict sums of those bottoms. Consumption is not one of
those nodes. Grid consumption stops being defined when either
self-consumption column is null, including from 2026-09-01 00:00 UTC.
Published gross consumption is estimated as two series split at that instant.
The later series is not appended to the earlier one, and a null is not written
as zero.

Training may use a label only once the reconstructed D+16 08:30
Europe/Copenhagen embargo has passed. That clock is not a verified
publication time, and the warehouse has no settlement vintage.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

from dk1_power.data.quality import COMMERCIAL_SELF_CONSUMPTION_END_UTC
from dk1_power.forecasting.origin import as_utc
from dk1_power.forecasting.physical_contract import reconstructed_settlement_available_at
from dk1_power.physical_forecasting.errors import PhysicalForecastError
from dk1_power.research.definitions import (
    COMMERCIAL_SELF_COLUMN,
    RENEWABLE_COLUMNS,
    SOLAR_SELF_COLUMN,
    finite_number,
    grid_consumption_mwh,
    renewable_hierarchy_nodes,
    sum_strict,
)

HIERARCHY_DEFINITION = "settlement_renewable_eleven_node"
GRID_CONSUMPTION_ID = "grid_consumption_mwh"
GRID_CONSUMPTION_DEFINITION = "grid_consumption_minus_both_self_consumption_columns"
GROSS_PRE_BREAK_ID = "gross_consumption_pre_break_mwh"
GROSS_PRE_BREAK_DEFINITION = "published_gross_consumption_before_2026-09-01T00:00Z"
GROSS_POST_BREAK_ID = "gross_consumption_post_break_mwh"
GROSS_POST_BREAK_DEFINITION = "published_gross_consumption_from_2026-09-01T00:00Z"
CONSUMPTION_LEVEL = "consumption"


def definition_applies(series_id: str, delivery_time_utc: datetime) -> bool:
    """Whether a delivery hour is inside the series definition.

    Renewable nodes stay applicable across the sample. Grid consumption and
    pre-break gross consumption stop at 2026-09-01 00:00 UTC. Post-break gross
    consumption starts at that instant. A forecast outside the window is not a
    forecast of that definition.
    """

    instant = as_utc(delivery_time_utc)
    if series_id == GROSS_POST_BREAK_ID:
        return instant >= COMMERCIAL_SELF_CONSUMPTION_END_UTC
    if series_id in {GRID_CONSUMPTION_ID, GROSS_PRE_BREAK_ID}:
        return instant < COMMERCIAL_SELF_CONSUMPTION_END_UTC
    return True


_SETTLEMENT_COLUMNS: tuple[str, ...] = (
    "hour_utc",
    "price_area",
    *RENEWABLE_COLUMNS,
    "gross_consumption_mwh",
    SOLAR_SELF_COLUMN,
    COMMERCIAL_SELF_COLUMN,
)


def series_catalog() -> tuple[dict[str, str], ...]:
    """Hierarchy nodes first, then the three consumption series."""

    rows = [
        {
            "series_id": node.name,
            "definition_id": HIERARCHY_DEFINITION,
            "node_level": node.level,
            "column": node.name,
        }
        for node in renewable_hierarchy_nodes()
    ]
    rows.extend(
        (
            {
                "series_id": GRID_CONSUMPTION_ID,
                "definition_id": GRID_CONSUMPTION_DEFINITION,
                "node_level": CONSUMPTION_LEVEL,
                "column": GRID_CONSUMPTION_ID,
            },
            {
                "series_id": GROSS_PRE_BREAK_ID,
                "definition_id": GROSS_PRE_BREAK_DEFINITION,
                "node_level": CONSUMPTION_LEVEL,
                "column": GROSS_PRE_BREAK_ID,
            },
            {
                "series_id": GROSS_POST_BREAK_ID,
                "definition_id": GROSS_POST_BREAK_DEFINITION,
                "node_level": CONSUMPTION_LEVEL,
                "column": GROSS_POST_BREAK_ID,
            },
        )
    )
    return tuple(rows)


def settlement_targets(row: dict[str, object], delivery_time_utc: datetime) -> dict[str, float | None]:
    """Targets for one settlement hour. Missing components stay missing."""

    instant = as_utc(delivery_time_utc)
    bottoms = {name: finite_number(row.get(name)) for name in RENEWABLE_COLUMNS}
    complete = all(value is not None for value in bottoms.values())
    targets: dict[str, float | None] = {}
    for node in renewable_hierarchy_nodes():
        targets[node.name] = sum_strict(row, node.columns) if complete else None
    targets[GRID_CONSUMPTION_ID] = grid_consumption_mwh(row)
    gross = finite_number(row.get("gross_consumption_mwh"))
    if instant >= COMMERCIAL_SELF_CONSUMPTION_END_UTC:
        targets[GROSS_PRE_BREAK_ID] = None
        targets[GROSS_POST_BREAK_ID] = gross
    else:
        targets[GROSS_PRE_BREAK_ID] = gross
        targets[GROSS_POST_BREAK_ID] = None
    return targets


def labels_from_rows(rows: list[dict[str, object]]) -> pd.DataFrame:
    """One row per settlement hour, with the embargo clock repeated on the row."""

    records = []
    for row in rows:
        instant = _hour(row.get("hour_utc"))
        if instant is None:
            continue
        record: dict[str, object] = {
            "delivery_time_utc": instant,
            "label_available_at_utc": reconstructed_settlement_available_at(instant),
        }
        record.update(settlement_targets(row, instant))
        records.append(record)
    if not records:
        return pd.DataFrame(columns=["delivery_time_utc", "label_available_at_utc"])
    frame = pd.DataFrame(records)
    frame["delivery_time_utc"] = pd.to_datetime(frame["delivery_time_utc"], utc=True)
    frame["label_available_at_utc"] = pd.to_datetime(frame["label_available_at_utc"], utc=True)
    return frame


def read_settlement_hours(path: Path, start_utc: datetime, end_utc: datetime) -> pd.DataFrame:
    """Read DK1 settlement hours in ``[start_utc, end_utc)``. No other columns."""

    if not path.exists():
        raise PhysicalForecastError(f"settlement warehouse not found: {path}")
    import duckdb

    selected = ", ".join(_SETTLEMENT_COLUMNS)
    query = f"SELECT {selected} FROM settlement_hour WHERE price_area = 'DK1' AND hour_utc >= ? AND hour_utc < ?"
    try:
        connection = duckdb.connect(str(path), read_only=True)
    except duckdb.Error as exc:
        raise PhysicalForecastError(f"could not open {path}: {exc}") from exc
    try:
        frame = connection.execute(query, [as_utc(start_utc), as_utc(end_utc)]).fetchdf()
    except duckdb.Error as exc:
        raise PhysicalForecastError(f"could not read settlement_hour: {exc}") from exc
    finally:
        connection.close()
    if frame.empty:
        return labels_from_rows([])
    records = frame.to_dict(orient="records")
    return labels_from_rows(records)


def _hour(value: object) -> datetime | None:
    if value is None:
        return None
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return as_utc(stamp.to_pydatetime())
