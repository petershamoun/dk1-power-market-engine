"""Hourly EUR price harmonisation and settlement diagnostic refresh.

No network access. Native hourly Elspot prices and native quarter-hour
day-ahead prices stay in their own tables. ``price_hour_eur`` is a derived
time average. Missing quarters are not interpolated. Negative and zero
prices are retained.

The DK1 transition used here is the final Elspot hour at 2025-09-30 21:00
UTC and the first DayAhead quarter at 2025-09-30 22:00 UTC.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Any

import numpy as np

from dk1_power.config import Settings
from dk1_power.data.accounting import diagnose_gross_consumption
from dk1_power.data.errors import StaleAnalyticalDataError
from dk1_power.data.quality import regime_labels
from dk1_power.data.schemas import SETTLEMENT
from dk1_power.data.storage import Warehouse, ensure_utc
from dk1_power.data.timestamps import (
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    hour_start,
    is_hour_start,
    quarter_starts_in_hour,
)

DERIVED_PRICE = "price_hour_eur"
DERIVED_SETTLEMENT = "settlement_diagnostics"


def run_transform(warehouse: Warehouse, settings: Settings, *, built_at: datetime) -> dict[str, int]:
    """Rebuild derived prices and settlement diagnostics from local tables."""

    settlement_rows = warehouse.fetch_all("settlement_hour")
    diagnostics: list[dict[str, Any]] = []
    for row in settlement_rows:
        hour = ensure_utc(row["hour_utc"])
        diagnostic = diagnose_gross_consumption(
            row,
            tolerance_mwh=settings.accounting_tolerance_mwh,
        )
        payload = diagnostic.as_columns()
        payload.update(regime_labels(hour))
        payload["hour_utc"] = hour
        payload["price_area"] = row["price_area"]
        diagnostics.append(payload)
    warehouse.update_settlement_diagnostics(diagnostics)

    prices = build_price_hours(
        warehouse.fetch_all("elspot_hour"),
        warehouse.fetch_all("dayahead_quarter"),
        built_at=built_at,
    )
    written = warehouse.replace_price_hours(prices)
    _export_processed(warehouse, settings)
    warehouse.replace_lineage(
        [
            {
                "derived_name": DERIVED_PRICE,
                "source_fingerprint": price_source_fingerprint(warehouse),
                "built_at": built_at,
            },
            {
                "derived_name": DERIVED_SETTLEMENT,
                "source_fingerprint": settlement_source_fingerprint(warehouse),
                "built_at": built_at,
            },
        ]
    )
    return {
        "settlement_rows": len(settlement_rows),
        "price_hours": written,
        "complete_price_hours": sum(1 for row in prices if row["completeness"] == "complete"),
        "incomplete_price_hours": sum(1 for row in prices if row["completeness"] != "complete"),
    }


def build_price_hours(
    elspot_rows: list[dict[str, Any]],
    dayahead_rows: list[dict[str, Any]],
    *,
    built_at: datetime,
) -> list[dict[str, Any]]:
    """Build the derived hourly EUR series for DK1.

    Hours at or before the final Elspot hour use ``SpotPriceEUR``. Later
    hours use the arithmetic mean of the four UTC quarters at minutes 00,
    15, 30 and 45. A duplicate, a misaligned quarter, a null quarter, or a
    missing quarter leaves the hourly price null and marks the hour
    incomplete. Four records are not enough when their timestamps collide
    or do not fall on those minutes.
    """

    hours: dict[tuple[datetime, str], dict[str, Any]] = {}
    for row in elspot_rows:
        hour = ensure_utc(row["hour_utc"])
        area = str(row["price_area"])
        if hour > ELSPOT_FINAL_HOUR_UTC:
            continue
        price = row.get("spot_price_eur")
        if not is_hour_start(hour):
            completeness = "incomplete"
            flag = "invalid_interval_alignment"
            value = None
        elif price is None or _is_nan(price):
            completeness = "missing_price"
            flag = "missing_price"
            value = None
        else:
            completeness = "complete"
            flag = ""
            value = float(price)
        hours[(hour, area)] = _price_row(
            hour=hour,
            area=area,
            price=value,
            source="Elspotprices",
            resolution="PT1H",
            quarter_count=None,
            completeness=completeness,
            flag=flag,
            built_at=built_at,
        )

    grouped: dict[tuple[datetime, str], list[tuple[datetime, float | None]]] = {}
    for row in dayahead_rows:
        instant = ensure_utc(row["time_utc"])
        if instant < DAYAHEAD_FIRST_QUARTER_UTC:
            continue
        area = str(row["price_area"])
        price = row.get("day_ahead_price_eur")
        value = None if price is None or _is_nan(price) else float(price)
        grouped.setdefault((hour_start(instant), area), []).append((instant, value))

    for (hour, area), observations in grouped.items():
        hours[(hour, area)] = _aggregate_quarter_hour(
            hour,
            area,
            observations,
            built_at=built_at,
        )
    return [hours[key] for key in sorted(hours)]


def _aggregate_quarter_hour(
    hour: datetime,
    area: str,
    observations: list[tuple[datetime, float | None]],
    *,
    built_at: datetime,
) -> dict[str, Any]:
    expected = set(quarter_starts_in_hour(hour))
    aligned: dict[datetime, list[float | None]] = {}
    flags: list[str] = []
    misaligned = False
    for instant, price in observations:
        if instant not in expected:
            misaligned = True
            continue
        aligned.setdefault(instant, []).append(price)
    if misaligned:
        flags.append("invalid_quarter_alignment")
    if any(len(values) > 1 for values in aligned.values()):
        flags.append("duplicate_quarters")
    if any(value is None for values in aligned.values() for value in values):
        flags.append("null_quarter_price")
    if len(aligned) != 4:
        flags.append("missing_quarters")
    quarter_count = len(aligned)
    clean = not flags
    if clean:
        prices = [aligned[instant][0] for instant in sorted(aligned)]
        value = float(np.mean(np.array(prices, dtype=np.float64), dtype=np.float64))
        completeness = "complete"
        flag = ""
    else:
        value = None
        completeness = "incomplete"
        flag = ",".join(sorted(set(flags)))
    return _price_row(
        hour=hour,
        area=area,
        price=value,
        source="DayAheadPrices",
        resolution="PT15M",
        quarter_count=quarter_count,
        completeness=completeness,
        flag=flag,
        built_at=built_at,
    )


def _price_row(
    *,
    hour: datetime,
    area: str,
    price: float | None,
    source: str,
    resolution: str,
    quarter_count: int | None,
    completeness: str,
    flag: str,
    built_at: datetime,
) -> dict[str, Any]:
    return {
        "hour_utc": hour,
        "delivery_time_utc": hour,
        "price_area": area,
        "price_eur": price,
        "source_dataset": source,
        "original_resolution": resolution,
        "quarter_count": quarter_count,
        "completeness": completeness,
        "quality_flag": flag,
        "built_at": built_at,
    }


def _export_processed(warehouse: Warehouse, settings: Settings) -> None:
    """Write derived parquet extracts. These files are rebuildable."""

    settings.processed_dir.mkdir(parents=True, exist_ok=True)
    price_path = settings.processed_dir / "price_hour_eur.parquet"
    accounting_path = settings.processed_dir / "settlement_accounting.parquet"
    prices = warehouse.fetch_all("price_hour_eur")
    settlement = warehouse.fetch_all("settlement_hour")
    _write_frame(price_path, prices)
    accounting_columns = [
        "hour_utc",
        "price_area",
        "gross_consumption_mwh",
        "derived_accounting_sum_mwh",
        "derived_accounting_discrepancy_mwh",
        "derived_missing_component_count",
        "derived_missing_components",
        "derived_accounting_status",
        "derived_solar_regime",
        "derived_self_consumption_regime",
        "derived_datahub_regime",
        "grid_loss_transmission_mwh",
        "grid_loss_distribution_mwh",
        "power_to_heat_mwh",
    ]
    trimmed = [{key: row.get(key) for key in accounting_columns} for row in settlement]
    _write_frame(accounting_path, trimmed)


def _write_frame(path: Any, rows: list[dict[str, Any]]) -> None:
    import pandas as pd

    if not rows:
        if path.exists():
            path.unlink()
        return
    frame = pd.DataFrame(rows)
    for column in ("hour_utc", "delivery_time_utc", "built_at", "retrieved_at"):
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column], utc=True)
    temporary = path.with_name(path.name + ".tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def analytical_freshness(warehouse: Warehouse) -> dict[str, str]:
    """Report whether each derived product matches the analytical source tables.

    The state is ``missing`` when transform has not recorded a fingerprint,
    ``current`` when the fingerprint matches the source tables, and ``stale``
    when a later source revision changed those tables. A failed ingestion does
    not change this fingerprint, because it does not change the analytical rows.
    """

    stored = warehouse.lineage_fingerprints()
    current = {
        DERIVED_PRICE: price_source_fingerprint(warehouse),
        DERIVED_SETTLEMENT: settlement_source_fingerprint(warehouse),
    }
    report: dict[str, str] = {}
    for name, fingerprint in current.items():
        if name not in stored:
            report[name] = "missing"
        elif stored[name] == fingerprint:
            report[name] = "current"
        else:
            report[name] = "stale"
    return report


def require_fresh_analytical(warehouse: Warehouse, derived_name: str) -> None:
    """Reject derived data that future modelling code must not treat as current."""

    state = analytical_freshness(warehouse).get(derived_name, "missing")
    if state != "current":
        raise StaleAnalyticalDataError(derived_name, state)


def price_source_fingerprint(warehouse: Warehouse) -> str:
    rows: list[list[object]] = []
    elspot_columns = ("hour_utc", "price_area", "spot_price_eur", "spot_price_dkk", "retrieval_batch_id")
    dayahead_columns = (
        "time_utc",
        "price_area",
        "time_dk",
        "day_ahead_price_eur",
        "day_ahead_price_dkk",
        "retrieval_batch_id",
    )
    for row in warehouse.fetch_all("elspot_hour"):
        rows.append(["Elspotprices", *[_canonical(row.get(column)) for column in elspot_columns]])
    for row in warehouse.fetch_all("dayahead_quarter"):
        rows.append(["DayAheadPrices", *[_canonical(row.get(column)) for column in dayahead_columns]])
    return _fingerprint(rows)


def settlement_source_fingerprint(warehouse: Warehouse) -> str:
    columns = tuple(field.analytical for field in SETTLEMENT.fields) + ("retrieval_batch_id",)
    rows = [[_canonical(row.get(column)) for column in columns] for row in warehouse.fetch_all("settlement_hour")]
    return _fingerprint(rows)


def _fingerprint(rows: list[list[object]]) -> str:
    encoded_rows = [json.dumps(row, separators=(",", ":"), default=str) for row in rows]
    encoded = json.dumps(sorted(encoded_rows), separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        return ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S%z")
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return format(value, ".17g")
    return value


def _is_nan(value: object) -> bool:
    return isinstance(value, float) and np.isnan(value)
