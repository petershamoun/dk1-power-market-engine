"""Join settlement hours to the derived hourly EUR price.

The research price is the stored complete price for every descriptive role,
including 2026. It is null before 2020 and when the derived hour is incomplete.
Price hours without settlement stay in ``build_price_panel`` so a price-only
study does not require an inner join to physical rows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd

from dk1_power.data.storage import ensure_utc
from dk1_power.data.timestamps import wall_time_in_copenhagen
from dk1_power.research.definitions import (
    ALL_EXCHANGES,
    COMMERCIAL_SELF_COLUMN,
    COMPONENT_LABELS,
    FOREIGN_EXCHANGES,
    SOLAR_SELF_COLUMN,
    dispatchable_reported_mwh,
    grid_consumption_mwh,
    in_descriptive_sample,
    meteorological_season,
    offshore_mwh,
    onshore_mwh,
    price_distribution_permitted,
    reported_renewable_share,
    residual_loads,
    sample_role,
    solar_size_mwh,
    strict_exchange,
    wind_mwh,
)

BOTTOM_COLUMNS = (
    "offshore_wind_lt_100mw_mwh",
    "offshore_wind_ge_100mw_mwh",
    "onshore_wind_lt_50kw_mwh",
    "onshore_wind_ge_50kw_mwh",
    "solar_power_lt_10kw_mwh",
    "solar_power_ge_10_lt_40kw_mwh",
    "solar_power_ge_40kw_mwh",
)


def _as_utc(value: object) -> datetime:
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if not isinstance(value, datetime):
        raise TypeError(f"expected a datetime, got {type(value).__name__}")
    return ensure_utc(value)


def build_hourly_panel(
    settlement_rows: list[dict[str, Any]],
    price_rows: list[dict[str, Any]],
) -> pd.DataFrame:
    """One row per settlement hour. Duplicate UTC keys raise."""

    prices: dict[datetime, dict[str, Any]] = {}
    for row in price_rows:
        instant = _as_utc(row["hour_utc"])
        if instant in prices:
            raise ValueError(f"duplicate derived price hour {instant.isoformat()}")
        prices[instant] = row
    records: list[dict[str, Any]] = []
    seen: set[datetime] = set()
    for row in settlement_rows:
        instant = _as_utc(row["hour_utc"])
        if instant in seen:
            raise ValueError(f"duplicate settlement hour {instant.isoformat()}")
        seen.add(instant)
        local = wall_time_in_copenhagen(instant)
        role = sample_role(local.date())
        loads = residual_loads(row)
        price = prices.get(instant)
        stored = _stored_price(price)
        research_price = stored if price_distribution_permitted(role) else None
        record: dict[str, Any] = {
            "hour_utc": instant,
            "local_date": local.date(),
            "local_year": local.year,
            "local_month": local.month,
            "local_hour": local.hour,
            "local_dow": local.weekday(),
            "season": meteorological_season(local.month),
            "sample_role": role,
            "accounting_status": row.get("derived_accounting_status"),
            "accounting_discrepancy_mwh": row.get("derived_accounting_discrepancy_mwh"),
            "solar_regime": row.get("derived_solar_regime"),
            "self_consumption_regime": row.get("derived_self_consumption_regime"),
            "offshore_mwh": offshore_mwh(row),
            "onshore_mwh": onshore_mwh(row),
            "wind_mwh": wind_mwh(row),
            "solar_size_mwh": solar_size_mwh(row),
            "solar_self_mwh": _plain(row.get(SOLAR_SELF_COLUMN)),
            "commercial_self_mwh": _plain(row.get(COMMERCIAL_SELF_COLUMN)),
            "grid_consumption_mwh": grid_consumption_mwh(row),
            "descriptive_included": in_descriptive_sample(local.date()),
            "central_power_mwh": _plain(row.get("central_power_mwh")),
            "local_power_mwh": _plain(row.get("local_power_mwh")),
            "commercial_power_mwh": _plain(row.get("commercial_power_mwh")),
            "hydro_power_mwh": _plain(row.get("hydro_power_mwh")),
            "unknown_prod_mwh": _plain(row.get("unknown_prod_mwh")),
            "gross_consumption_mwh": _plain(row.get("gross_consumption_mwh")),
            "dispatchable_mwh": dispatchable_reported_mwh(row),
            "renewable_share": reported_renewable_share(row),
            "net_foreign_exchange_mwh": strict_exchange(row, FOREIGN_EXCHANGES),
            "net_exchange_including_great_belt_mwh": strict_exchange(row, ALL_EXCHANGES),
            "price_eur": research_price,
            "price_eur_stored": stored,
            "price_completeness": None if price is None else price.get("completeness"),
            "price_source": None if price is None else price.get("source_dataset"),
            "price_resolution": None if price is None else price.get("original_resolution"),
            "grid_loss_transmission_mwh": _plain(row.get("grid_loss_transmission_mwh")),
            "grid_loss_distribution_mwh": _plain(row.get("grid_loss_distribution_mwh")),
            "grid_loss_interconnectors_mwh": _plain(row.get("grid_loss_interconnectors_mwh")),
        }
        for name in BOTTOM_COLUMNS:
            record[name] = _plain(row.get(name))
        for name in ALL_EXCHANGES:
            record[name] = _plain(row.get(name))
        for name, result in loads.items():
            record[f"rl_{name}_mwh"] = result.value_mwh
            record[f"rl_{name}_status"] = result.status
        records.append(record)
    frame = pd.DataFrame.from_records(records)
    if frame.empty:
        return frame
    return frame.sort_values("hour_utc").reset_index(drop=True)


def build_price_panel(price_rows: list[dict[str, Any]]) -> pd.DataFrame:
    """One row per derived hourly price, including hours with no settlement."""

    records: list[dict[str, Any]] = []
    seen: set[datetime] = set()
    for row in price_rows:
        instant = _as_utc(row["hour_utc"])
        if instant in seen:
            raise ValueError(f"duplicate derived price hour {instant.isoformat()}")
        seen.add(instant)
        local = wall_time_in_copenhagen(instant)
        role = sample_role(local.date())
        stored = _stored_price(row)
        records.append(
            {
                "hour_utc": instant,
                "local_date": local.date(),
                "local_year": local.year,
                "local_month": local.month,
                "local_hour": local.hour,
                "local_dow": local.weekday(),
                "season": meteorological_season(local.month),
                "sample_role": role,
                "descriptive_included": in_descriptive_sample(local.date()),
                "price_eur": stored if price_distribution_permitted(role) else None,
                "price_eur_stored": stored,
                "price_completeness": row.get("completeness"),
                "price_source": row.get("source_dataset"),
                "price_resolution": row.get("original_resolution"),
            }
        )
    frame = pd.DataFrame.from_records(records)
    if frame.empty:
        return frame
    return frame.sort_values("hour_utc").reset_index(drop=True)


def component_columns() -> dict[str, str]:
    """Panel column to display label. Order is the chart order."""

    return dict(COMPONENT_LABELS)


def _plain(value: object) -> float | None:
    from dk1_power.research.definitions import finite_number

    return finite_number(value)


def _stored_price(row: dict[str, Any] | None) -> float | None:
    if row is None or row.get("completeness") != "complete":
        return None
    return _plain(row.get("price_eur"))
