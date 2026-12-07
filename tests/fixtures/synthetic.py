"""SYNTHETIC fixtures.

These records are constructed for tests. They are not Energinet observations
and must not be described as source data.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from dk1_power.data.schemas import DATASETS, GROSS_CONSUMPTION_ADDENDS, DatasetSpec, accepted_units
from dk1_power.data.timestamps import expected_utc_interval_starts, wall_time_in_copenhagen

SYNTHETIC_LABEL = "SYNTHETIC — not an Energinet observation"


def metadata_payload(
    spec: DatasetSpec,
    *,
    drop: set[str] | None = None,
    retype: dict[str, str] | None = None,
    extra: str | None = None,
    resolution: str | None = None,
    reunit: dict[str, str] | None = None,
    descriptions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Metadata shaped like the Energinet document, with the verified columns."""

    dropped = drop or set()
    replacements = retype or {}
    units = reunit or {}
    described = descriptions or {}
    type_by_kind = {
        "utc": "datetime",
        "local_timestamp": "datetime",
        "issue_timestamp": "datetime",
        "string": "string",
        "number": "number",
    }
    columns: list[dict[str, Any]] = []
    for field in spec.fields:
        if field.source in dropped:
            continue
        column: dict[str, Any] = {
            "dbColumn": field.source,
            "dataType": replacements.get(field.source, type_by_kind[field.kind]),
            "unit": units.get(field.source, accepted_units(field)[0]),
        }
        if field.source in described:
            column["description"] = described[field.source]
        if field.source in spec.key_fields:
            column["primaryKeyIndex"] = spec.key_fields.index(field.source) + 1
        columns.append(column)
    if extra:
        columns.append({"dbColumn": extra, "dataType": "string", "unit": ""})
    return {
        "datasetName": spec.name,
        "resolution": spec.resolution if resolution is None else resolution,
        "filterColumn": spec.utc_field,
        "lastMetadataUpdate": "2026-01-08T11:23:36",
        "columns": columns,
        "synthetic": SYNTHETIC_LABEL,
    }


def utc_text(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def local_text(instant: datetime) -> str:
    return wall_time_in_copenhagen(instant).strftime("%Y-%m-%dT%H:%M:%S")


def settlement_record(
    instant: datetime,
    *,
    addend: float = 1.5,
    overrides: dict[str, Any] | None = None,
    recompute_gross: bool = True,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "HourUTC": utc_text(instant),
        "HourDK": local_text(instant),
        "PriceArea": "DK1",
        "GridLossTransmissionMWh": 10.0,
        "GridLossDistributionMWh": 4.0,
        "GridLossInterconnectorsMWh": 1.0,
        "PowerToHeatMWh": 7.0,
    }
    for name in GROSS_CONSUMPTION_ADDENDS:
        record[name] = addend
    if overrides:
        record.update(overrides)
    if recompute_gross:
        record["GrossConsumptionMWh"] = float(
            sum(record[name] for name in GROSS_CONSUMPTION_ADDENDS if record[name] is not None)
        )
    record["synthetic"] = SYNTHETIC_LABEL
    return record


def settlement_day(local_day: date, **kwargs: Any) -> list[dict[str, Any]]:
    return [
        settlement_record(instant, **kwargs) for instant in expected_utc_interval_starts(local_day, timedelta(hours=1))
    ]


def elspot_record(instant: datetime, price: float, *, dkk: float | None = None) -> dict[str, Any]:
    return {
        "HourUTC": utc_text(instant),
        "HourDK": local_text(instant),
        "PriceArea": "DK1",
        "SpotPriceEUR": price,
        "SpotPriceDKK": price * 7.46 if dkk is None else dkk,
        "synthetic": SYNTHETIC_LABEL,
    }


def quarter_record(instant: datetime, price: float) -> dict[str, Any]:
    return {
        "TimeUTC": utc_text(instant),
        "TimeDK": local_text(instant),
        "PriceArea": "DK1",
        "DayAheadPriceEUR": price,
        "DayAheadPriceDKK": price * 7.4659,
        "synthetic": SYNTHETIC_LABEL,
    }


def forecast_record(
    instant: datetime,
    forecast_type: str,
    *,
    day_ahead: float | None = 10.0,
    current: float | None = 12.0,
    issue: datetime | None = None,
) -> dict[str, Any]:
    issued = issue or (instant + timedelta(minutes=5))
    return {
        "HourUTC": utc_text(instant),
        "HourDK": local_text(instant),
        "PriceArea": "DK1",
        "ForecastType": forecast_type,
        "ForecastDayAhead": day_ahead,
        "ForecastIntraday": 11.0,
        "Forecast5Hour": None,
        "Forecast1Hour": None,
        "ForecastCurrent": current,
        "TimestampUTC": utc_text(issued),
        "TimestampDK": local_text(issued),
        "synthetic": SYNTHETIC_LABEL,
    }


def spec(name: str) -> DatasetSpec:
    return DATASETS[name]
