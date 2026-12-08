"""Physical definitions used by the Phase 2A studies.

The formulas follow the published gross-consumption identity in
``docs/data_source_audit.md`` section D. A null component is never replaced
with zero. Electricity prices are not an input to any physical sum.

Residual load is an ex-post accounting rearrangement. It is not an
independent demand meter and it is not the Nord Pool bid stack.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from dk1_power.data.timestamps import local_window_to_utc

# Danish local calendar windows. End dates are exclusive.
# Roles are chronological labels for a later forecasting experiment.
# Descriptive research uses every role from DEVELOPMENT_START onward, including
# 2026. Once those outcomes are described, 2026 is not an untouched holdout.
DEVELOPMENT_START = date(2020, 1, 1)
DEVELOPMENT_END = date(2025, 1, 1)
VALIDATION_END = date(2026, 1, 1)
EXAMINED_START = VALIDATION_END
DESCRIPTIVE_ROLES: tuple[str, ...] = ("development", "validation", "examined")
# A capture rate is not treated as meaningful at or below this reference price.
NEAR_ZERO_REFERENCE_EUR = 1.0
# Mathematical forecast-coherence tolerance. Source accounting uses a wider tolerance.
FORECAST_COHERENCE_TOLERANCE = 1e-6

# Pre-specified before the historical sample was inspected for this milestone.
# 500 MWh in one hour is 500 MW of average power, a round DK1 capacity scale.
# Bins are half-open and aligned to multiples of this width, including negatives.
BIN_WIDTH_MWH = 500.0
# Conditional price quantiles are reported only when a bin has at least this
# many hours. Smaller bins stay in the count table and are not drawn.
MIN_BIN_COUNT = 100
# Reporting threshold for a high day-ahead price. Not an estimated breakpoint.
HIGH_PRICE_EUR = 150.0
EXACT_ZERO_EUR = 1e-9

OFFSHORE_COLUMNS: tuple[str, ...] = (
    "offshore_wind_lt_100mw_mwh",
    "offshore_wind_ge_100mw_mwh",
)
ONSHORE_COLUMNS: tuple[str, ...] = (
    "onshore_wind_lt_50kw_mwh",
    "onshore_wind_ge_50kw_mwh",
)
WIND_COLUMNS: tuple[str, ...] = OFFSHORE_COLUMNS + ONSHORE_COLUMNS
SOLAR_SIZE_COLUMNS: tuple[str, ...] = (
    "solar_power_lt_10kw_mwh",
    "solar_power_ge_10_lt_40kw_mwh",
    "solar_power_ge_40kw_mwh",
)
SOLAR_SELF_COLUMN = "solar_power_self_con_mwh"
COMMERCIAL_SELF_COLUMN = "local_power_self_con_mwh"
# Exchanges that were non-null on the audited 2019 and later sample days.
CONTINUOUS_EXCHANGES: tuple[str, ...] = (
    "exchange_no_mwh",
    "exchange_se_mwh",
    "exchange_ge_mwh",
    "exchange_great_belt_mwh",
)
# NL is often a stored zero. GB is null until the series begins. A null in
# either column is an omission, not a measured zero.
OPTIONAL_EXCHANGES: tuple[str, ...] = (
    "exchange_nl_mwh",
    "exchange_gb_mwh",
)
FOREIGN_EXCHANGES: tuple[str, ...] = (
    "exchange_no_mwh",
    "exchange_se_mwh",
    "exchange_ge_mwh",
    "exchange_nl_mwh",
    "exchange_gb_mwh",
)
ALL_EXCHANGES: tuple[str, ...] = FOREIGN_EXCHANGES + ("exchange_great_belt_mwh",)
DISPATCHABLE_COLUMNS: tuple[str, ...] = (
    "central_power_mwh",
    "local_power_mwh",
    "commercial_power_mwh",
    "hydro_power_mwh",
    "unknown_prod_mwh",
)
# Reported categories excluding both self-consumption columns. This is not
# total domestic generation: hydro may overlap local power, and unknown
# production is unclassified.
GRID_REPORTED_COLUMNS: tuple[str, ...] = (
    "central_power_mwh",
    "local_power_mwh",
    "commercial_power_mwh",
    *WIND_COLUMNS,
    "hydro_power_mwh",
    *SOLAR_SIZE_COLUMNS,
    "unknown_prod_mwh",
)
RENEWABLE_COLUMNS: tuple[str, ...] = WIND_COLUMNS + SOLAR_SIZE_COLUMNS

COMPONENT_LABELS: dict[str, str] = {
    "offshore_mwh": "Offshore wind",
    "onshore_mwh": "Onshore wind",
    "solar_size_mwh": "Solar size classes",
    "solar_self_mwh": "Solar self-consumption residual",
    "commercial_self_mwh": "Commercial self-consumption",
    "central_power_mwh": "Central power",
    "local_power_mwh": "Local power",
    "commercial_power_mwh": "Commercial power",
    "hydro_power_mwh": "Hydro",
    "unknown_prod_mwh": "Unknown production",
}


@dataclass(frozen=True)
class ResidualLoad:
    """One ex-post residual-load candidate for a single hour."""

    name: str
    value_mwh: float | None
    status: str
    missing: tuple[str, ...]
    load_definition: str
    renewable_definition: str
    accounting_boundary: str
    unit: str = "MWh"


@dataclass(frozen=True)
class HierarchyProposal:
    """A candidate physical hierarchy. ``supported`` is an accounting judgment."""

    name: str
    top_description: str
    bottom_columns: tuple[str, ...]
    excluded: tuple[str, ...]
    supported: bool
    reason: str


def finite_number(value: object) -> float | None:
    """Return a finite float, or None. Booleans and nulls are not numbers."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, np.integer | np.floating):
        number = float(value)
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def sum_strict(row: Mapping[str, Any], columns: tuple[str, ...]) -> float | None:
    """Sum every column. Return None if any column is null or non-finite.

    Null is not replaced with zero. An empty column list is not a sum.
    """

    if not columns:
        raise ValueError("columns must not be empty")
    values: list[float] = []
    for name in columns:
        number = finite_number(row.get(name))
        if number is None:
            return None
        values.append(number)
    return float(np.sum(np.asarray(values, dtype=np.float64), dtype=np.float64))


def _missing(row: Mapping[str, Any], columns: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name for name in columns if finite_number(row.get(name)) is None)


def sample_role(local_day: date) -> str:
    """Classify a Danish local calendar day.

    ``boundary`` is before 1 January 2020 and is kept so that classification
    change can be described. ``development`` is 2020–2024, ``validation`` is
    2025, and ``examined`` is 2026 onward. Descriptive research includes
    ``examined`` prices. That role records that those outcomes have been
    inspected, so they are not an untouched model-selection holdout.
    """

    if local_day < DEVELOPMENT_START:
        return "boundary"
    if local_day < DEVELOPMENT_END:
        return "development"
    if local_day < VALIDATION_END:
        return "validation"
    return "examined"


def price_distribution_permitted(role: str) -> bool:
    """True for every descriptive role, including examined 2026 outcomes."""

    return role in DESCRIPTIVE_ROLES


def in_descriptive_sample(local_day: date) -> bool:
    """Observations from local 1 January 2020 onward, including partial years."""

    return local_day >= DEVELOPMENT_START


def expected_hour_count(start: date, end: date) -> int:
    """UTC hours in a half-open Danish local window, including 23- and 25-hour days."""

    start_utc, end_utc = local_window_to_utc(start, end)
    seconds = (end_utc - start_utc).total_seconds()
    if seconds <= 0 or seconds % 3600 != 0:
        raise ValueError("local window does not cover a positive integer number of hours")
    return int(seconds // 3600)


def meteorological_season(month: int) -> str:
    if month in {12, 1, 2}:
        return "winter"
    if month in {3, 4, 5}:
        return "spring"
    if month in {6, 7, 8}:
        return "summer"
    if month in {9, 10, 11}:
        return "autumn"
    raise ValueError("month must be 1..12")


def bin_left_edge(value: float, width: float = BIN_WIDTH_MWH) -> float:
    """Left edge of the half-open bin ``[k*width, (k+1)*width)`` containing ``value``."""

    if not math.isfinite(value):
        raise ValueError("value must be finite")
    if width <= 0 or not math.isfinite(width):
        raise ValueError("width must be a positive finite number")
    return math.floor(value / width) * width


def offshore_mwh(row: Mapping[str, Any]) -> float | None:
    return sum_strict(row, OFFSHORE_COLUMNS)


def onshore_mwh(row: Mapping[str, Any]) -> float | None:
    return sum_strict(row, ONSHORE_COLUMNS)


def wind_mwh(row: Mapping[str, Any]) -> float | None:
    return sum_strict(row, WIND_COLUMNS)


def solar_size_mwh(row: Mapping[str, Any]) -> float | None:
    return sum_strict(row, SOLAR_SIZE_COLUMNS)


def dispatchable_reported_mwh(row: Mapping[str, Any]) -> float | None:
    """Central, local, commercial, hydro and unknown production.

    Hydro is kept separate from local power inside this sum. The sum does
    not establish that the two columns are free of overlap.
    """

    return sum_strict(row, DISPATCHABLE_COLUMNS)


def reported_renewable_share(row: Mapping[str, Any]) -> float | None:
    """Wind plus solar size classes, divided by reported generation ex self-consumption.

    The denominator is not total domestic generation. The share is undefined
    when any denominator component is null, or when the denominator is not
    strictly positive. Self-consumption is in neither the numerator nor the
    denominator.
    """

    numerator = sum_strict(row, RENEWABLE_COLUMNS)
    denominator = sum_strict(row, GRID_REPORTED_COLUMNS)
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def _exchange_for_residual(
    row: Mapping[str, Any],
) -> tuple[float | None, tuple[str, ...], str]:
    missing_continuous = _missing(row, CONTINUOUS_EXCHANGES)
    if missing_continuous:
        return None, missing_continuous, "undefined"
    omissions = _missing(row, OPTIONAL_EXCHANGES)
    present = CONTINUOUS_EXCHANGES + tuple(name for name in OPTIONAL_EXCHANGES if name not in omissions)
    total = sum_strict(row, present)
    if total is None:
        return None, missing_continuous + omissions, "undefined"
    if omissions:
        return total, omissions, "omitted_null_exchange"
    return total, (), "complete"


def grid_consumption_mwh(row: Mapping[str, Any]) -> float | None:
    """Gross consumption minus both self-consumption columns.

    Null self-consumption is not replaced with zero. After commercial
    self-consumption ends, this grid measure is unavailable. It is not
    spliced to gross consumption.
    """

    gross = finite_number(row.get("gross_consumption_mwh"))
    solar_self = finite_number(row.get(SOLAR_SELF_COLUMN))
    commercial_self = finite_number(row.get(COMMERCIAL_SELF_COLUMN))
    if gross is None or solar_self is None or commercial_self is None:
        return None
    return float(gross - solar_self - commercial_self)


def residual_loads(row: Mapping[str, Any]) -> dict[str, ResidualLoad]:
    """Zone residual demand, a domestic production residual, and a gross residual.

    Zone residual demand is the primary price comparison. It is grid
    consumption minus offshore wind, onshore wind and the solar size classes.
    Realised exchanges are not subtracted. The series is undefined when grid
    consumption is undefined, including when commercial self-consumption is
    null. It is not spliced to the gross-based residual.

    The domestic series subtracts signed exchange. When the published identity
    closes and the same null addends are omitted, it equals central plus local
    plus commercial plus hydro plus unknown. That is a domestic production
    residual, not independent residual demand.
    """

    grid = grid_consumption_mwh(row)
    wind = wind_mwh(row)
    solar = solar_size_mwh(row)
    renewable_missing = _missing(row, (*WIND_COLUMNS, *SOLAR_SIZE_COLUMNS))
    grid_missing = _missing(row, ("gross_consumption_mwh", SOLAR_SELF_COLUMN, COMMERCIAL_SELF_COLUMN))
    zone_missing = grid_missing + renewable_missing
    zone_definition = "Grid consumption minus settlement offshore wind, onshore wind and the three solar size classes"
    renewable_definition = "Settlement offshore wind, onshore wind, and three solar size classes"
    zone_boundary = (
        "Primary residual demand. Realised exchanges are not subtracted. "
        "Unavailable when either self-consumption column is null. Not spliced to the gross residual. "
        "Not the Nord Pool bid stack."
    )
    if grid is None or wind is None or solar is None:
        zone = ResidualLoad(
            name="zone",
            value_mwh=None,
            status="undefined",
            missing=zone_missing,
            load_definition=zone_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=zone_boundary,
        )
    else:
        zone = ResidualLoad(
            name="zone",
            value_mwh=float(grid - wind - solar),
            status="defined",
            missing=(),
            load_definition=zone_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=zone_boundary,
        )
    exchange, exchange_missing, exchange_state = _exchange_for_residual(row)
    domestic_missing = zone_missing + (() if exchange_state != "undefined" else exchange_missing)
    domestic_boundary = (
        "Domestic production residual. Signed exchange is removed. When the published "
        "identity closes, the value equals central + local + commercial + hydro + unknown, "
        "with the same null addends omitted. It is not independent residual demand."
    )
    domestic_definition = zone_definition + ", minus signed exchange"
    if grid is None or wind is None or solar is None or exchange is None:
        domestic = ResidualLoad(
            name="domestic",
            value_mwh=None,
            status="undefined",
            missing=domestic_missing,
            load_definition=domestic_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=domestic_boundary,
        )
    else:
        domestic = ResidualLoad(
            name="domestic",
            value_mwh=float(grid - exchange - wind - solar),
            status="defined" if exchange_state == "complete" else "defined_with_exchange_omissions",
            missing=exchange_missing,
            load_definition=domestic_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=domestic_boundary,
        )
    gross_number = finite_number(row.get("gross_consumption_mwh"))
    gross_missing = _missing(row, ("gross_consumption_mwh", *WIND_COLUMNS, *SOLAR_SIZE_COLUMNS))
    gross_boundary = (
        "Separate gross-based residual. Both self-consumption columns and signed exchange "
        "remain inside published gross consumption. Not spliced onto zone residual demand "
        "across the commercial self-consumption break."
    )
    gross_definition = "Published GrossConsumptionMWh minus settlement wind and solar size classes"
    if gross_number is None or wind is None or solar is None:
        gross = ResidualLoad(
            name="gross_based",
            value_mwh=None,
            status="undefined",
            missing=gross_missing,
            load_definition=gross_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=gross_boundary,
        )
    else:
        gross = ResidualLoad(
            name="gross_based",
            value_mwh=float(gross_number - wind - solar),
            status="defined",
            missing=(),
            load_definition=gross_definition,
            renewable_definition=renewable_definition,
            accounting_boundary=gross_boundary,
        )
    return {"domestic": domestic, "zone": zone, "gross_based": gross}


def renewable_partition(row: Mapping[str, Any]) -> tuple[float | None, dict[str, float] | None]:
    """Bottom-level renewable series and their sum, or (None, None) if any is null."""

    bottoms: dict[str, float] = {}
    for name in RENEWABLE_COLUMNS:
        number = finite_number(row.get(name))
        if number is None:
            return None, None
        bottoms[name] = number
    total = float(np.sum(np.asarray(list(bottoms.values()), dtype=np.float64), dtype=np.float64))
    return total, bottoms


def wind_partition(row: Mapping[str, Any]) -> tuple[float | None, dict[str, float] | None]:
    bottoms: dict[str, float] = {}
    for name in WIND_COLUMNS:
        number = finite_number(row.get(name))
        if number is None:
            return None, None
        bottoms[name] = number
    total = float(np.sum(np.asarray(list(bottoms.values()), dtype=np.float64), dtype=np.float64))
    return total, bottoms


def coherent(bottom: Mapping[str, float], top: float, tolerance: float = FORECAST_COHERENCE_TOLERANCE) -> bool:
    """The future reconciliation check ``sum(bottom) == top`` within tolerance."""

    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    total = float(np.sum(np.asarray(list(bottom.values()), dtype=np.float64), dtype=np.float64))
    return abs(total - top) < tolerance


def hierarchy_proposals() -> tuple[HierarchyProposal, ...]:
    """Accounting judgments. They do not depend on a fitted model."""

    return (
        HierarchyProposal(
            name="settlement_wind",
            top_description=(
                "Settlement wind: offshore below 100 MW plus offshore at or above 100 MW "
                "plus onshore below 50 kW plus onshore at or above 50 kW"
            ),
            bottom_columns=WIND_COLUMNS,
            excluded=(
                "Forecasts_Hour offshore and onshore",
                "solar",
                "hydro",
                "thermal",
                "self-consumption",
                "unknown production",
                "exchanges",
            ),
            supported=True,
            reason=(
                "The audit treats the two offshore settlement columns as additive settlement "
                "offshore wind and the two onshore columns as additive settlement onshore wind, "
                "provided each hour has all four values. Those sums are not the Forecasts_Hour "
                "categories. The top is settlement wind, not domestic generation."
            ),
        ),
        HierarchyProposal(
            name="settlement_renewables_excluding_self_consumption",
            top_description=(
                "Settlement wind plus the three solar size classes, from the observed "
                "local 1 January 2020 classification boundary onward"
            ),
            bottom_columns=RENEWABLE_COLUMNS,
            excluded=(
                "SolarPowerSelfConMWh",
                "hydro",
                "central, local and commercial power",
                "unknown production",
                "self-consumption",
                "exchanges",
                "Forecasts_Hour technology names",
            ),
            supported=True,
            reason=(
                "From the observed 2020 boundary the three solar size columns are a production "
                "split distinct from the solar self-consumption residual. Adding them to "
                "settlement wind does not use hydro, so the unresolved hydro-in-local overlap "
                "does not enter this top. The top is not total domestic generation. It is not "
                "valid for hours in which any bottom series is null, and it is not the pre-2020 "
                "solar concept, when all solar sat in SolarPowerSelfConMWh."
            ),
        ),
        HierarchyProposal(
            name="settlement_renewable_eleven_node",
            top_description=(
                "Eleven-node settlement renewable hierarchy: two offshore classes, two onshore "
                "classes, three solar size classes, then offshore, onshore, solar and renewable aggregates"
            ),
            bottom_columns=RENEWABLE_COLUMNS,
            excluded=(
                "SolarPowerSelfConMWh",
                "hydro",
                "central, local and commercial power",
                "unknown production",
                "self-consumption",
                "exchanges",
                "total domestic generation",
            ),
            supported=True,
            reason=(
                "The seven settlement columns are size classes within offshore wind, onshore wind "
                "and solar from the observed local 1 January 2020 boundary, on hours where all seven "
                "are non-null. Offshore is the sum of its two columns, onshore of its two, and solar "
                "of its three. The renewable node is the sum of those three aggregates. The hierarchy "
                "is not total domestic generation. A null bottom leaves that hour out. Coherence of a "
                "forecast on this tree uses the 1e-6 mathematical tolerance, which is separate from "
                "the source-accounting tolerance."
            ),
        ),
        HierarchyProposal(
            name="total_domestic_generation",
            top_description="A single domestic generation total from 2005 through 2026",
            bottom_columns=(),
            excluded=("not identified",),
            supported=False,
            reason=(
                "Hydro may remain inside local power. Commercial self-consumption overlaps "
                "solar self-consumption by an unknown amount and ends at 2026-09-01 00:00 UTC. "
                "Unknown production is unclassified. Solar changes meaning at local 1 January 2020. "
                "Exchanges close the gross-consumption identity and are not domestic generation. "
                "A summing matrix for total domestic generation would double-count or relabel."
            ),
        ),
    )


def strict_exchange(row: Mapping[str, Any], columns: tuple[str, ...]) -> float | None:
    """Signed exchange sum. Null in any requested column makes the sum undefined."""

    return sum_strict(row, columns)


def is_negative_price(price: float) -> bool:
    return price < 0.0


def is_exact_zero_price(price: float) -> bool:
    return abs(price) <= EXACT_ZERO_EUR


def is_high_price(price: float, threshold: float = HIGH_PRICE_EUR) -> bool:
    return price >= threshold


def development_window() -> tuple[date, date]:
    return DEVELOPMENT_START, DEVELOPMENT_END


@dataclass(frozen=True)
class HierarchyNode:
    """One node of the eleven-node settlement renewable hierarchy."""

    name: str
    level: str
    parent: str | None
    columns: tuple[str, ...]


def renewable_hierarchy_nodes() -> tuple[HierarchyNode, ...]:
    """Seven bottoms, three technology aggregates and the renewable total.

    The renewable node is not total domestic generation.
    """

    parents = {
        **dict.fromkeys(OFFSHORE_COLUMNS, "offshore"),
        **dict.fromkeys(ONSHORE_COLUMNS, "onshore"),
        **dict.fromkeys(SOLAR_SIZE_COLUMNS, "solar"),
    }
    nodes = [
        HierarchyNode(name=column, level="bottom", parent=parents[column], columns=(column,))
        for column in RENEWABLE_COLUMNS
    ]
    nodes.extend(
        [
            HierarchyNode("offshore", "technology", "renewable", OFFSHORE_COLUMNS),
            HierarchyNode("onshore", "technology", "renewable", ONSHORE_COLUMNS),
            HierarchyNode("solar", "technology", "renewable", SOLAR_SIZE_COLUMNS),
            HierarchyNode("renewable", "aggregate", None, RENEWABLE_COLUMNS),
        ]
    )
    if len(nodes) != 11:
        raise ValueError("the settlement renewable hierarchy has eleven nodes")
    return tuple(nodes)
