"""Metadata hashing and compatibility checks against the dataset contract."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from dk1_power.data.errors import SchemaError
from dk1_power.data.schemas import (
    DATASETS,
    FORECAST_TYPES,
    DatasetMetadata,
    DatasetSpec,
    FieldKind,
    accepted_resolution_labels,
    accepted_units,
)
from dk1_power.data.timestamps import (
    TimestampParseError,
    is_hour_start,
    is_quarter_start,
    parse_source_utc,
    timestamps_consistent,
)

_EXPECTED_TYPE: dict[FieldKind, str] = {
    "utc": "datetime",
    "local_timestamp": "datetime",
    "issue_timestamp": "datetime",
    "string": "string",
    "number": "number",
}


@dataclass(frozen=True)
class MetadataCheck:
    dataset: str
    metadata_hash: str
    last_metadata_update: str | None
    extra_columns: tuple[str, ...]
    primary_key: tuple[str, ...]


def metadata_hash(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def parse_metadata(payload: dict[str, object]) -> DatasetMetadata:
    if not isinstance(payload, dict):
        raise SchemaError("metadata response is not a JSON object")
    try:
        return DatasetMetadata.model_validate(payload)
    except Exception as exc:
        raise SchemaError(f"metadata response could not be parsed: {exc}") from exc


def check_metadata(spec: DatasetSpec, payload: dict[str, object]) -> MetadataCheck:
    """Reject metadata that cannot support analytical promotion.

    Column names, data types, the primary key, the native resolution, and
    physical or price units are all part of the contract. An incompatible
    unit or resolution is not converted. Extra columns are returned so the
    caller can keep them in the raw snapshot. They are not silently ignored.
    """

    meta = parse_metadata(payload)
    if meta.dataset_name != spec.name:
        raise SchemaError(f"metadata datasetName {meta.dataset_name!r} does not match {spec.name!r}")
    _check_resolution(spec, meta.resolution)
    by_name = {column.db_column: column for column in meta.columns}
    missing = [name for name in spec.required_columns if name not in by_name]
    if missing:
        raise SchemaError(f"{spec.name} metadata is missing required columns: {', '.join(missing)}")
    type_errors: list[str] = []
    for field in spec.fields:
        column = by_name[field.source]
        actual = column.data_type
        expected = _EXPECTED_TYPE[field.kind]
        if actual != expected:
            type_errors.append(f"{field.source} is {actual}, expected {expected}")
        actual_unit = "" if column.unit is None else column.unit.strip()
        allowed_units = accepted_units(field)
        if actual_unit not in allowed_units:
            rendered = ", ".join(repr(unit) if unit else "(blank)" for unit in allowed_units)
            type_errors.append(
                f"{field.source} unit {column.unit!r} is incompatible; accepted representations are {rendered}"
            )
        if column.description and not _timestamp_semantics_ok(field.kind, column.description):
            type_errors.append(
                f"{field.source} description does not support the verified {field.kind} timestamp semantics"
            )
    if type_errors:
        raise SchemaError(f"{spec.name} metadata is incompatible: {'; '.join(type_errors)}")
    primary = tuple(
        column.db_column
        for column in sorted(
            (column for column in meta.columns if column.primary_key_index),
            key=lambda column: column.primary_key_index or 0,
        )
    )
    if primary != spec.key_fields:
        raise SchemaError(f"{spec.name} primary key {primary} does not match {spec.key_fields}")
    extra = tuple(name for name in by_name if name not in spec.column_kinds)
    return MetadataCheck(
        dataset=spec.name,
        metadata_hash=metadata_hash(payload),
        last_metadata_update=meta.last_metadata_update,
        extra_columns=extra,
        primary_key=primary,
    )


def check_records(
    spec: DatasetSpec,
    records: list[dict[str, object]],
    *,
    extra_columns: tuple[str, ...] = (),
    price_area: str = "DK1",
) -> tuple[str, ...]:
    """Validate record objects. Returns unexpected column names.

    Structural failures raise ``SchemaError`` and block analytical promotion.
    They include the wrong price area, a non-finite number, a missing key,
    a misaligned native interval, a local timestamp that contradicts UTC, a
    repeated canonical UTC key, and an unknown forecast identifier.

    A negative price, a negative solar residual, and an implausible loss
    value are finite source numbers. They are not rejected here and are not
    clipped. Quality checks report those separately as warnings.
    """

    allowed_extra = set(extra_columns)
    unexpected: set[str] = set()
    problems: list[str] = []
    canonical_rows: dict[tuple[object, ...], int] = {}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            problems.append(f"record {index} is not an object")
            continue
        for name in spec.required_columns:
            if name not in record:
                problems.append(f"record {index} is missing {name}")
        for name in spec.key_fields:
            if record.get(name) is None:
                problems.append(f"record {index} has a null key field {name}")
        area = record.get("PriceArea")
        if area is not None and str(area) != price_area:
            problems.append(f"record {index} PriceArea {area!r} does not match the requested price area {price_area}")
        if spec.name == "Forecasts_Hour":
            forecast_type = record.get("ForecastType")
            if forecast_type is not None and forecast_type not in FORECAST_TYPES:
                problems.append(
                    f"record {index} ForecastType {forecast_type!r} is not one of {', '.join(FORECAST_TYPES)}"
                )
        utc_value = record.get(spec.utc_field)
        instant = None
        if isinstance(utc_value, str):
            try:
                instant = parse_source_utc(utc_value)
            except TimestampParseError:
                problems.append(f"record {index} {spec.utc_field} {utc_value!r} is not a UTC timestamp")
            else:
                aligned = is_hour_start(instant) if spec.step_minutes == 60 else is_quarter_start(instant)
                if not aligned:
                    problems.append(
                        f"record {index} {spec.utc_field} is not aligned to the native {spec.resolution} interval"
                    )
        local_value = record.get(spec.local_field)
        if instant is not None and isinstance(utc_value, str) and isinstance(local_value, str):
            if not timestamps_consistent(utc_value, local_value):
                problems.append(
                    f"record {index} {spec.local_field} {local_value!r} contradicts {spec.utc_field} {utc_value!r}"
                )
        if spec.name == "Forecasts_Hour":
            issue_utc = record.get("TimestampUTC")
            issue_local = record.get("TimestampDK")
            if isinstance(issue_utc, str) and isinstance(issue_local, str):
                if not timestamps_consistent(issue_utc, issue_local):
                    problems.append(f"record {index} TimestampDK contradicts TimestampUTC")
        for field in spec.fields:
            value = record.get(field.source)
            if value is None or field.source not in record:
                continue
            if field.kind == "number":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    problems.append(
                        f"record {index} column {field.source} is {type(value).__name__}, expected a number or null"
                    )
                elif isinstance(value, float) and not math.isfinite(value):
                    problems.append(f"record {index} column {field.source} is not a finite number")
            elif not isinstance(value, str):
                problems.append(
                    f"record {index} column {field.source} is {type(value).__name__}, expected a string or null"
                )
        for name in record:
            if name not in spec.column_kinds and name not in allowed_extra:
                unexpected.add(str(name))
        canonical = analytical_identity(spec, record)
        if None not in canonical:
            previous = canonical_rows.get(canonical)
            if previous is not None:
                problems.append(
                    f"record {index} repeats the analytical UTC key {canonical} already used by record {previous}"
                )
            else:
                canonical_rows[canonical] = index
    if problems:
        preview = "; ".join(problems[:8])
        raise SchemaError(f"{spec.name} records failed schema validation: {preview}")
    return tuple(sorted(unexpected))


def analytical_identity(spec: DatasetSpec, record: dict[str, object]) -> tuple[object, ...]:
    """Canonical analytical key.

    UTC components are timezone-aware instants. ``2024-06-15T00:00:00`` and
    ``2024-06-15T00:00:00Z`` are the same delivery instant. ``PriceArea`` and
    ``ForecastType`` stay in the key where the analytical table uses them.
    Day-ahead identity is ``TimeUTC`` and ``PriceArea``. ``TimeDK`` remains in
    the raw record and is not part of this key.
    """

    kinds = {field.analytical: field.kind for field in spec.fields}
    values: list[object] = []
    for analytical in spec.analytical_keys:
        source = spec.source_by_analytical[analytical]
        value = record.get(source)
        if kinds.get(analytical) == "utc" and isinstance(value, str):
            try:
                value = parse_source_utc(value)
            except TimestampParseError:
                pass
        values.append(value)
    return tuple(values)


def _check_resolution(spec: DatasetSpec, resolution: str | None) -> None:
    actual = "" if resolution is None else resolution.strip()
    allowed = accepted_resolution_labels(spec)
    if actual not in allowed:
        rendered = ", ".join(repr(label) for label in allowed)
        raise SchemaError(
            f"{spec.name} resolution {resolution!r} is incompatible with native {spec.resolution}. "
            f"Accepted representations are {rendered}. The resolution was not converted."
        )


def _timestamp_semantics_ok(kind: str, description: str) -> bool:
    """True when a non-empty metadata description supports the column's zone.

    An empty description does not state a zone, so it is not a contradiction.
    UTC columns must mention UTC. Danish local columns must mention Danish
    time or DK time. This is the wording Energinet uses in the column text.
    """

    text = description.lower()
    if kind in {"utc", "issue_timestamp"}:
        return "utc" in text
    if kind == "local_timestamp":
        return "danish" in text or "dk time" in text
    return True


def known_dataset_names() -> tuple[str, ...]:
    return tuple(DATASETS)
