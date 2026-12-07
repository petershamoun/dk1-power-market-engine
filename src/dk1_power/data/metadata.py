"""Metadata hashing and compatibility checks against the dataset contract."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from dk1_power.data.errors import SchemaError
from dk1_power.data.schemas import DATASETS, DatasetMetadata, DatasetSpec, FieldKind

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
    """Reject a metadata document that drops or retypes a required column.

    Extra columns are returned so the caller can keep them in the raw
    snapshot and raise a quality issue. They are not silently ignored.
    """

    meta = parse_metadata(payload)
    if meta.dataset_name != spec.name:
        raise SchemaError(f"metadata datasetName {meta.dataset_name!r} does not match {spec.name!r}")
    by_name = {column.db_column: column for column in meta.columns}
    missing = [name for name in spec.required_columns if name not in by_name]
    if missing:
        raise SchemaError(f"{spec.name} metadata is missing required columns: {', '.join(missing)}")
    type_errors: list[str] = []
    for field in spec.fields:
        actual = by_name[field.source].data_type
        expected = _EXPECTED_TYPE[field.kind]
        if actual != expected:
            type_errors.append(f"{field.source} is {actual}, expected {expected}")
    if type_errors:
        raise SchemaError(f"{spec.name} metadata types are incompatible: {'; '.join(type_errors)}")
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
) -> tuple[str, ...]:
    """Validate record objects. Returns unexpected column names.

    Required keys must be present. Numeric columns must be JSON numbers or
    null. Timestamp columns must be strings or null. Key fields must be
    non-null. A change of type is an incompatible schema, not a null.
    """

    allowed_extra = set(extra_columns)
    unexpected: set[str] = set()
    problems: list[str] = []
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
        for field in spec.fields:
            value = record.get(field.source)
            if value is None or field.source not in record:
                continue
            if field.kind == "number":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    problems.append(
                        f"record {index} column {field.source} is {type(value).__name__}, expected a number or null"
                    )
            elif not isinstance(value, str):
                problems.append(
                    f"record {index} column {field.source} is {type(value).__name__}, expected a string or null"
                )
        for name in record:
            if name not in spec.column_kinds and name not in allowed_extra:
                unexpected.add(str(name))
    if problems:
        preview = "; ".join(problems[:8])
        raise SchemaError(f"{spec.name} records failed schema validation: {preview}")
    return tuple(sorted(unexpected))


def known_dataset_names() -> tuple[str, ...]:
    return tuple(DATASETS)
