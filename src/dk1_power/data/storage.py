"""Immutable raw snapshots and the local DuckDB warehouse.

Raw Parquet files are never overwritten. A later retrieval of a revised
settlement hour is a new batch. Analytical tables keep the latest
successfully promoted retrieval. Incomplete batches stay on disk and are
not promoted. Rebuild reads complete snapshots only and does not use the
network.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel, ConfigDict, Field

from dk1_power.config import Settings
from dk1_power.data.errors import SchemaError
from dk1_power.data.schemas import (
    ANALYTICAL_TABLES,
    DATASETS,
    FORECAST_DAY_AHEAD_SCHEDULE,
    DatasetSpec,
    FieldKind,
)
from dk1_power.data.timestamps import TimestampParseError, parse_source_utc

_PROVENANCE = (
    "source_dataset",
    "retrieval_batch_id",
    "retrieved_at",
    "metadata_hash",
    "metadata_last_update",
)

_SETTLEMENT_DERIVED = (
    "derived_accounting_sum_mwh",
    "derived_accounting_discrepancy_mwh",
    "derived_missing_component_count",
    "derived_missing_components",
    "derived_accounting_status",
    "derived_solar_regime",
    "derived_self_consumption_regime",
    "derived_datahub_regime",
)

_FORECAST_EXTRAS = (
    ("forecast_current_issued_at", "TIMESTAMPTZ"),
    ("day_ahead_scheduled_publication", "VARCHAR"),
    ("day_ahead_verified_available_at", "VARCHAR"),
    ("day_ahead_eligible_11h_d1", "BOOLEAN"),
)

_RETRIEVAL_NOTE = (
    "retrieved_at is when this client stored the response. It is not the "
    "publication time, not a verified availability time, and not a vintage id."
)


class RawManifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    dataset: str
    batch_id: str
    retrieved_at: datetime
    status: str
    metadata_hash: str
    metadata_last_update: str | None = None
    record_count: int
    excluded_count: int = 0
    extra_columns: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    local_start: date | None = None
    local_end_exclusive: date | None = None
    request: dict[str, Any] = Field(default_factory=dict)
    pages: list[dict[str, int]] = Field(default_factory=list)
    message: str = ""
    note: str = _RETRIEVAL_NOTE


@dataclass(frozen=True)
class Snapshot:
    manifest: RawManifest
    observations_path: Path
    directory: Path


@dataclass(frozen=True)
class Provenance:
    batch_id: str
    retrieved_at: datetime
    metadata_hash: str
    metadata_last_update: str | None


class Warehouse:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.path = settings.warehouse_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(self.path))
        self._init_schema()

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Warehouse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def table_counts(self) -> dict[str, int]:
        names = (
            "settlement_hour",
            "elspot_hour",
            "dayahead_quarter",
            "forecast_hour",
            "price_hour_eur",
            "ingestion_runs",
            "data_quality_issues",
        )
        return {name: int(self.con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in names}

    def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.con.execute(
            """
            SELECT run_id, dataset, mode, status, local_start, local_end_exclusive,
                   started_at, finished_at, record_count, page_count, batch_id,
                   promoted, message
            FROM ingestion_runs
            ORDER BY started_at DESC
            LIMIT ?
            """,
            [limit],
        ).fetchall()
        columns = [
            "run_id",
            "dataset",
            "mode",
            "status",
            "local_start",
            "local_end_exclusive",
            "started_at",
            "finished_at",
            "record_count",
            "page_count",
            "batch_id",
            "promoted",
            "message",
        ]
        return [dict(zip(columns, row, strict=True)) for row in rows]

    def record_run(
        self,
        *,
        run_id: str,
        dataset: str,
        mode: str,
        status: str,
        local_start: date | None,
        local_end_exclusive: date | None,
        started_at: datetime,
        finished_at: datetime,
        record_count: int,
        page_count: int,
        batch_id: str | None,
        promoted: bool,
        message: str,
    ) -> None:
        self.con.execute(
            """
            INSERT INTO ingestion_runs (
                run_id, dataset, mode, status, local_start, local_end_exclusive,
                started_at, finished_at, record_count, page_count, batch_id,
                promoted, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                run_id,
                dataset,
                mode,
                status,
                local_start,
                local_end_exclusive,
                started_at,
                finished_at,
                record_count,
                page_count,
                batch_id,
                promoted,
                message,
            ],
        )

    def successful_windows(self, dataset: str) -> list[tuple[date, date]]:
        rows = self.con.execute(
            """
            SELECT local_start, local_end_exclusive
            FROM ingestion_runs
            WHERE dataset = ?
              AND status = 'success'
              AND promoted = TRUE
              AND local_start IS NOT NULL
              AND local_end_exclusive IS NOT NULL
            """,
            [dataset],
        ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def promote(
        self,
        spec: DatasetSpec,
        records: list[dict[str, Any]],
        provenance: Provenance,
    ) -> int:
        """Upsert a complete batch. The caller has already validated it."""

        table = ANALYTICAL_TABLES[spec.name]
        rows = [_analytical_row(spec, record, provenance) for record in records]
        columns = _insert_columns(spec)
        self._replace_keys(table, spec.analytical_keys, columns, rows)
        return len(rows)

    def rebuild_dataset(self, dataset: str) -> int:
        """Replace one analytical table from complete raw snapshots.

        The latest ``retrieved_at`` wins for each source key. Incomplete
        snapshots are ignored. Derived settlement columns are cleared until
        transform runs again.
        """

        spec = DATASETS[dataset]
        table = ANALYTICAL_TABLES[dataset]
        chosen: dict[tuple[object, ...], tuple[datetime, str, dict[str, Any], Snapshot]] = {}
        snapshots = sorted(
            self.complete_snapshots(dataset),
            key=lambda snap: (snap.manifest.retrieved_at, snap.manifest.batch_id),
        )
        for snapshot in snapshots:
            for record in read_raw_records(snapshot.observations_path):
                key = tuple(record.get(field) for field in spec.key_fields)
                current = chosen.get(key)
                if current is None or snapshot.manifest.retrieved_at >= current[0]:
                    chosen[key] = (
                        snapshot.manifest.retrieved_at,
                        snapshot.manifest.batch_id,
                        record,
                        snapshot,
                    )
        rows: list[dict[str, Any]] = []
        for _retrieved_at, _batch_id, record, snapshot in chosen.values():
            provenance = Provenance(
                batch_id=snapshot.manifest.batch_id,
                retrieved_at=snapshot.manifest.retrieved_at,
                metadata_hash=snapshot.manifest.metadata_hash,
                metadata_last_update=snapshot.manifest.metadata_last_update,
            )
            rows.append(_analytical_row(spec, record, provenance))
        columns = _insert_columns(spec)
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.execute(f"DELETE FROM {table}")
            if rows:
                self._insert_rows(table, columns, rows)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return len(rows)

    def replace_price_hours(self, rows: list[dict[str, Any]]) -> int:
        columns = (
            "hour_utc",
            "delivery_time_utc",
            "price_area",
            "price_eur",
            "source_dataset",
            "original_resolution",
            "quarter_count",
            "completeness",
            "quality_flag",
            "built_at",
        )
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.execute("DELETE FROM price_hour_eur")
            if rows:
                self._insert_rows("price_hour_eur", columns, rows)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return len(rows)

    def update_settlement_diagnostics(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        sql = """
            UPDATE settlement_hour SET
                derived_accounting_sum_mwh = ?,
                derived_accounting_discrepancy_mwh = ?,
                derived_missing_component_count = ?,
                derived_missing_components = ?,
                derived_accounting_status = ?,
                derived_solar_regime = ?,
                derived_self_consumption_regime = ?,
                derived_datahub_regime = ?
            WHERE hour_utc = ? AND price_area = ?
        """
        payload = [
            [
                row["derived_accounting_sum_mwh"],
                row["derived_accounting_discrepancy_mwh"],
                row["derived_missing_component_count"],
                row["derived_missing_components"],
                row["derived_accounting_status"],
                row["derived_solar_regime"],
                row["derived_self_consumption_regime"],
                row["derived_datahub_regime"],
                row["hour_utc"],
                row["price_area"],
            ]
            for row in rows
        ]
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.executemany(sql, payload)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def replace_quality_issues(self, issues: list[dict[str, Any]]) -> int:
        columns = (
            "issue_id",
            "detected_at",
            "dataset",
            "issue_type",
            "severity",
            "expectation",
            "scope",
            "affected_fields",
            "delivery_utc",
            "price_area",
            "message",
            "details_json",
            "blocks_other_fields",
        )
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.execute("DELETE FROM data_quality_issues")
            if issues:
                self._insert_rows("data_quality_issues", columns, issues)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return len(issues)

    def fetch_all(self, table: str) -> list[dict[str, Any]]:
        if table not in {
            "settlement_hour",
            "elspot_hour",
            "dayahead_quarter",
            "forecast_hour",
            "price_hour_eur",
            "ingestion_runs",
            "data_quality_issues",
        }:
            raise ValueError(f"unknown table {table}")
        cursor = self.con.execute(f"SELECT * FROM {table}")
        columns = [item[0] for item in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

    def write_raw_snapshot(
        self,
        spec: DatasetSpec,
        *,
        batch_id: str,
        retrieved_at: datetime,
        records: list[dict[str, Any]],
        excluded: list[dict[str, Any]],
        status: str,
        metadata_hash: str,
        metadata_last_update: str | None,
        extra_columns: list[str],
        local_start: date | None,
        local_end_exclusive: date | None,
        request: dict[str, Any],
        pages: list[dict[str, int]],
        message: str,
    ) -> Snapshot:
        directory = self.settings.raw_dir / spec.name / batch_id
        directory.mkdir(parents=True, exist_ok=True)
        columns = list(spec.required_columns) + [name for name in extra_columns if name not in spec.required_columns]
        observations = directory / "observations.parquet"
        _write_records_parquet(observations, spec, columns, records)
        if excluded:
            _write_records_parquet(directory / "excluded.parquet", spec, columns, excluded)
        manifest = RawManifest(
            dataset=spec.name,
            batch_id=batch_id,
            retrieved_at=retrieved_at,
            status=status,
            metadata_hash=metadata_hash,
            metadata_last_update=metadata_last_update,
            record_count=len(records),
            excluded_count=len(excluded),
            extra_columns=extra_columns,
            columns=columns,
            local_start=local_start,
            local_end_exclusive=local_end_exclusive,
            request=request,
            pages=pages,
            message=message,
        )
        _atomic_json(directory / "manifest.json", manifest.model_dump(mode="json"))
        return Snapshot(manifest=manifest, observations_path=observations, directory=directory)

    def complete_snapshots(self, dataset: str) -> list[Snapshot]:
        root = self.settings.raw_dir / dataset
        if not root.exists():
            return []
        found: list[Snapshot] = []
        for manifest_path in sorted(root.glob("*/manifest.json")):
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = RawManifest.model_validate(payload)
            if manifest.status != "complete":
                continue
            observations = manifest_path.parent / "observations.parquet"
            if observations.exists():
                found.append(
                    Snapshot(
                        manifest=manifest,
                        observations_path=observations,
                        directory=manifest_path.parent,
                    )
                )
        return found

    def _replace_keys(
        self,
        table: str,
        keys: tuple[str, ...],
        columns: tuple[str, ...],
        rows: list[dict[str, Any]],
    ) -> None:
        self.con.execute("BEGIN TRANSACTION")
        try:
            if rows:
                self.con.execute("DROP TABLE IF EXISTS _batch")
                self.con.execute(f"CREATE TEMP TABLE _batch AS SELECT * FROM {table} WHERE FALSE")
                self._insert_rows("_batch", columns, rows)
                predicate = " AND ".join(f"_batch.{key} = {table}.{key}" for key in keys)
                self.con.execute(f"DELETE FROM {table} WHERE EXISTS (SELECT 1 FROM _batch WHERE {predicate})")
                named = ", ".join(columns)
                self.con.execute(f"INSERT INTO {table} ({named}) SELECT {named} FROM _batch")
                self.con.execute("DROP TABLE _batch")
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def _insert_rows(self, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
        named = ", ".join(columns)
        placeholders = ", ".join(["?"] * len(columns))
        payload = [[row.get(column) for column in columns] for row in rows]
        self.con.executemany(
            f"INSERT INTO {table} ({named}) VALUES ({placeholders})",
            payload,
        )

    def _init_schema(self) -> None:
        for spec in DATASETS.values():
            table = ANALYTICAL_TABLES[spec.name]
            column_sql = [_column_ddl(field.analytical, field.kind) for field in spec.fields]
            column_sql.extend(f"{name} {sql_type}" for name, sql_type in _provenance_ddl())
            if spec.name == "ProductionConsumptionSettlement":
                column_sql.extend(
                    [
                        "derived_accounting_sum_mwh DOUBLE",
                        "derived_accounting_discrepancy_mwh DOUBLE",
                        "derived_missing_component_count INTEGER",
                        "derived_missing_components VARCHAR",
                        "derived_accounting_status VARCHAR",
                        "derived_solar_regime VARCHAR",
                        "derived_self_consumption_regime VARCHAR",
                        "derived_datahub_regime VARCHAR",
                    ]
                )
            if spec.name == "Forecasts_Hour":
                column_sql.extend(f"{name} {sql_type}" for name, sql_type in _FORECAST_EXTRAS)
            keys = ", ".join(spec.analytical_keys)
            self.con.execute(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(column_sql)}, PRIMARY KEY ({keys}))")
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS price_hour_eur (
                hour_utc TIMESTAMPTZ,
                delivery_time_utc TIMESTAMPTZ,
                price_area VARCHAR,
                price_eur DOUBLE,
                source_dataset VARCHAR,
                original_resolution VARCHAR,
                quarter_count INTEGER,
                completeness VARCHAR,
                quality_flag VARCHAR,
                built_at TIMESTAMPTZ,
                PRIMARY KEY (hour_utc, price_area)
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS ingestion_runs (
                run_id VARCHAR PRIMARY KEY,
                dataset VARCHAR,
                mode VARCHAR,
                status VARCHAR,
                local_start DATE,
                local_end_exclusive DATE,
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                record_count INTEGER,
                page_count INTEGER,
                batch_id VARCHAR,
                promoted BOOLEAN,
                message VARCHAR
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS data_quality_issues (
                issue_id VARCHAR PRIMARY KEY,
                detected_at TIMESTAMPTZ,
                dataset VARCHAR,
                issue_type VARCHAR,
                severity VARCHAR,
                expectation VARCHAR,
                scope VARCHAR,
                affected_fields VARCHAR,
                delivery_utc TIMESTAMPTZ,
                price_area VARCHAR,
                message VARCHAR,
                details_json VARCHAR,
                blocks_other_fields BOOLEAN
            )
            """
        )


def read_raw_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    table = pq.read_table(path)
    columns = table.to_pydict()
    records: list[dict[str, Any]] = []
    for index in range(table.num_rows):
        records.append({name: columns[name][index] for name in table.column_names})
    return records


def _analytical_row(
    spec: DatasetSpec,
    record: dict[str, Any],
    provenance: Provenance,
) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for field in spec.fields:
        value = record.get(field.source)
        if field.kind == "utc":
            if value is None:
                raise SchemaError(f"{spec.name} key {field.source} is null")
            try:
                row[field.analytical] = parse_source_utc(str(value))
            except TimestampParseError as exc:
                raise SchemaError(f"{spec.name} has an invalid {field.source}: {value!r}") from exc
        elif field.kind == "number":
            row[field.analytical] = None if value is None else float(value)
        else:
            row[field.analytical] = None if value is None else str(value)
    row["source_dataset"] = spec.name
    row["retrieval_batch_id"] = provenance.batch_id
    row["retrieved_at"] = provenance.retrieved_at
    row["metadata_hash"] = provenance.metadata_hash
    row["metadata_last_update"] = provenance.metadata_last_update
    if spec.name == "Forecasts_Hour":
        raw_issue = record.get("TimestampUTC")
        if raw_issue is None:
            row["forecast_current_issued_at"] = None
        else:
            try:
                row["forecast_current_issued_at"] = parse_source_utc(str(raw_issue))
            except TimestampParseError as exc:
                raise SchemaError(f"Forecasts_Hour has an invalid TimestampUTC: {raw_issue!r}") from exc
        row["day_ahead_scheduled_publication"] = FORECAST_DAY_AHEAD_SCHEDULE
        row["day_ahead_verified_available_at"] = None
        row["day_ahead_eligible_11h_d1"] = False
    return row


def _insert_columns(spec: DatasetSpec) -> tuple[str, ...]:
    names = [field.analytical for field in spec.fields]
    names.extend(_PROVENANCE)
    if spec.name == "Forecasts_Hour":
        names.extend(name for name, _sql_type in _FORECAST_EXTRAS)
    return tuple(names)


def _column_ddl(name: str, kind: FieldKind) -> str:
    if kind == "utc":
        sql_type = "TIMESTAMPTZ"
    elif kind == "number":
        sql_type = "DOUBLE"
    else:
        sql_type = "VARCHAR"
    return f"{name} {sql_type}"


def _provenance_ddl() -> tuple[tuple[str, str], ...]:
    return (
        ("source_dataset", "VARCHAR"),
        ("retrieval_batch_id", "VARCHAR"),
        ("retrieved_at", "TIMESTAMPTZ"),
        ("metadata_hash", "VARCHAR"),
        ("metadata_last_update", "VARCHAR"),
    )


def _write_records_parquet(
    path: Path,
    spec: DatasetSpec,
    columns: list[str],
    records: list[dict[str, Any]],
) -> None:
    arrays: list[pa.Array] = []
    fields: list[pa.Field] = []
    for column in columns:
        kind = spec.column_kinds.get(column)
        values = [record.get(column) for record in records]
        if kind == "number":
            fields.append(pa.field(column, pa.float64(), nullable=True))
            arrays.append(
                pa.array(
                    [None if value is None else float(value) for value in values],
                    type=pa.float64(),
                )
            )
        else:
            fields.append(pa.field(column, pa.string(), nullable=True))
            arrays.append(
                pa.array(
                    [None if value is None else str(value) for value in values],
                    type=pa.string(),
                )
            )
    table = pa.table(arrays, schema=pa.schema(fields)) if columns else pa.table({})
    _atomic_parquet(path, table)


def _atomic_parquet(path: Path, table: pa.Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        pq.write_table(table, temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
