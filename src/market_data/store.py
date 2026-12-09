"""Raw snapshots and the neighbour-price DuckDB file.

The database path is ``neighbour_prices.duckdb`` under the package root.
The DK1 file ``data/warehouse/dk1.duckdb`` is never opened.

Each retrieval attempt is a new snapshot. Files are not overwritten. A
snapshot is reusable only after its parquet bytes match the manifest
checksum. A ``.partial`` file or a parquet without a manifest is not a
completed retrieval.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from market_data.plan import PriceBatch

DK1_WAREHOUSE_NAME = "dk1.duckdb"
_ATTEMPT_NAME = re.compile(r"^a(\d{4})\.parquet(?:\.partial)?$")
RECOVERY_PROCEDURE = (
    "The original snapshot was left in place and was not reused. "
    "Keep the mismatched parquet and manifest for inspection. "
    "Rerun the same command: a new attempt is written beside them and does not overwrite this pair. "
    "To restore a damaged parquet, replace it with a copy whose SHA-256 equals snapshot_sha256 "
    "in the manifest, then rerun."
)


class SnapshotIntegrityError(Exception):
    """A snapshot on disk does not match its manifest, or the pair is incomplete."""

    def __init__(self, message: str, *, path: Path) -> None:
        super().__init__(f"{message} {RECOVERY_PROCEDURE}")
        self.path = path


@dataclass(frozen=True)
class Snapshot:
    logical_id: str
    snapshot_id: str
    path: Path
    manifest_path: Path
    sha256: str
    record_count: int
    request_started_at: datetime
    retrieved_at: datetime


class NeighbourStore:
    """Local store for neighbour prices. Constructing it does not use the network."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.raw_dir = root / "raw"
        self.db_path = root / "neighbour_prices.duckdb"
        _refuse_dk1_warehouse(self.db_path)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        import duckdb

        self.con = duckdb.connect(str(self.db_path))
        self._init_schema()

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> NeighbourStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def attempt_dir(self, logical_id: str) -> Path:
        return self.raw_dir / logical_id

    def status(self, logical_id: str) -> str | None:
        row = self.con.execute("SELECT status FROM batch_run WHERE batch_id = ?", [logical_id]).fetchone()
        if row is None:
            return None
        return str(row[0])

    def is_complete(self, logical_id: str) -> bool:
        return self.status(logical_id) == "complete"

    def recorded_snapshot_id(self, logical_id: str) -> str | None:
        row = self.con.execute("SELECT snapshot_id FROM batch_run WHERE batch_id = ?", [logical_id]).fetchone()
        if row is None or row[0] is None or row[0] == "":
            return None
        return str(row[0])

    def run_counts(self, logical_id: str) -> tuple[int, int, int, int]:
        row = self.con.execute(
            """
            SELECT observed_count, expected_count, missing_count, null_count
            FROM batch_run WHERE batch_id = ?
            """,
            [logical_id],
        ).fetchone()
        if row is None:
            return (0, 0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]), int(row[3]))

    def next_attempt_number(self, logical_id: str) -> int:
        directory = self.attempt_dir(logical_id)
        if not directory.exists():
            return 1
        highest = 0
        for path in directory.iterdir():
            match = _ATTEMPT_NAME.match(path.name)
            if match is not None:
                highest = max(highest, int(match.group(1)))
        return highest + 1

    def write_snapshot(
        self,
        batch: PriceBatch,
        logical_id: str,
        records: list[dict[str, Any]],
        pages: list[dict[str, int]],
        *,
        request_started_at: datetime,
        retrieved_at: datetime,
        request: dict[str, str],
    ) -> Snapshot:
        """Write one new attempt. An existing attempt file is not replaced."""

        number = self.next_attempt_number(logical_id)
        snapshot_id = f"a{number:04d}"
        directory = self.attempt_dir(logical_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{snapshot_id}.parquet"
        manifest_path = directory / f"{snapshot_id}.manifest.json"
        if path.exists() or manifest_path.exists():
            raise FileExistsError(f"snapshot {snapshot_id} for {logical_id} already exists and is immutable")
        canonical = [
            json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False) for record in records
        ]
        partial = path.with_name(path.name + ".partial")
        table = pa.table({"record_json": pa.array(canonical, type=pa.string())})
        pq.write_table(table, partial)
        _fsync(partial)
        os.replace(partial, path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {
            "logical_id": logical_id,
            "snapshot_id": snapshot_id,
            "dataset": batch.dataset,
            "local_start": batch.local_start.isoformat(),
            "local_end_exclusive": batch.local_end.isoformat(),
            "zones": list(batch.zones),
            "resolution": batch.resolution,
            "request_started_at": request_started_at.isoformat(),
            "retrieved_at": retrieved_at.isoformat(),
            "record_count": len(records),
            "page_count": len(pages),
            "pages": pages,
            "snapshot_sha256": digest,
            "request": request,
        }
        partial_manifest = manifest_path.with_name(manifest_path.name + ".partial")
        partial_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        _fsync(partial_manifest)
        os.replace(partial_manifest, manifest_path)
        return Snapshot(
            logical_id,
            snapshot_id,
            path,
            manifest_path,
            digest,
            len(records),
            request_started_at,
            retrieved_at,
        )

    def pending_snapshot(self, logical_id: str) -> tuple[Snapshot | None, list[Path]]:
        """Newest checksum-valid attempt that has not been recorded, plus corrupt paths.

        Only the newest completed pair can be a crash between the snapshot
        write and the batch record. Older pairs were already applied. Corrupt
        files are left on disk. A parquet without a manifest, and a
        ``.partial`` file, are not completed attempts.
        """

        recorded = self.recorded_snapshot_id(logical_id)
        valid: list[Snapshot] = []
        corrupt: list[Path] = []
        directory = self.attempt_dir(logical_id)
        if not directory.exists():
            return None, []
        numbers = sorted(
            {int(match.group(1)) for path in directory.iterdir() if (match := _ATTEMPT_NAME.match(path.name))}
        )
        for number in numbers:
            snapshot_id = f"a{number:04d}"
            path = directory / f"{snapshot_id}.parquet"
            manifest_path = directory / f"{snapshot_id}.manifest.json"
            if not path.exists() or not manifest_path.exists():
                continue
            try:
                valid.append(self.verify_snapshot(logical_id, snapshot_id))
            except SnapshotIntegrityError:
                corrupt.append(path)
        if not valid:
            return None, corrupt
        newest = valid[-1]
        if newest.snapshot_id != recorded:
            return newest, corrupt
        return None, corrupt

    def verify_snapshot(self, logical_id: str, snapshot_id: str) -> Snapshot:
        directory = self.attempt_dir(logical_id)
        path = directory / f"{snapshot_id}.parquet"
        manifest_path = directory / f"{snapshot_id}.manifest.json"
        if not path.exists() or not manifest_path.exists():
            raise SnapshotIntegrityError(
                f"snapshot {snapshot_id} for {logical_id} is not a completed pair",
                path=path,
            )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        declared = str(manifest.get("snapshot_sha256", ""))
        if declared != digest:
            raise SnapshotIntegrityError(
                f"snapshot {snapshot_id} checksum {digest} does not match manifest {declared}",
                path=path,
            )
        if str(manifest.get("logical_id")) != logical_id or str(manifest.get("snapshot_id")) != snapshot_id:
            raise SnapshotIntegrityError(
                f"snapshot {snapshot_id} manifest identity does not match {logical_id}",
                path=path,
            )
        return Snapshot(
            logical_id,
            snapshot_id,
            path,
            manifest_path,
            digest,
            int(manifest["record_count"]),
            _parse_time(str(manifest["request_started_at"])),
            _parse_time(str(manifest["retrieved_at"])),
        )

    def read_verified(self, snapshot: Snapshot) -> list[dict[str, Any]]:
        checked = self.verify_snapshot(snapshot.logical_id, snapshot.snapshot_id)
        if checked.sha256 != snapshot.sha256:
            raise SnapshotIntegrityError(
                f"snapshot {snapshot.snapshot_id} changed after it was verified",
                path=snapshot.path,
            )
        column = pq.read_table(checked.path).column("record_json").to_pylist()
        if len(column) != checked.record_count:
            raise SnapshotIntegrityError(
                f"snapshot {snapshot.snapshot_id} has {len(column)} rows, manifest says {checked.record_count}",
                path=checked.path,
            )
        return [json.loads(item) for item in column]

    def merge_native(
        self,
        batch: PriceBatch,
        rows: list[dict[str, Any]],
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> list[dict[str, Any]]:
        """Fill gaps. A finite price already stored is not replaced or deleted."""

        zone_marks = ", ".join(["?"] * len(batch.zones))
        zone_params = list(batch.zones)
        self.con.execute("BEGIN TRANSACTION")
        try:
            existing = self.con.execute(
                f"""
                SELECT delivery_time_utc, price_area, source_dataset
                FROM native_price
                WHERE source_dataset = ?
                  AND price_area IN ({zone_marks})
                  AND delivery_time_utc >= ?
                  AND delivery_time_utc < ?
                  AND price_eur IS NOT NULL
                """,
                [batch.dataset, *zone_params, window_start, window_end],
            ).fetchall()
            protected = {(_as_utc(row[0]), str(row[1]), str(row[2])) for row in existing}
            self.con.execute(
                f"""
                DELETE FROM native_price
                WHERE source_dataset = ?
                  AND price_area IN ({zone_marks})
                  AND delivery_time_utc >= ?
                  AND delivery_time_utc < ?
                  AND price_eur IS NULL
                """,
                [batch.dataset, *zone_params, window_start, window_end],
            )
            fresh = [
                row
                for row in rows
                if (_as_utc(row["delivery_time_utc"]), str(row["price_area"]), str(row["source_dataset"]))
                not in protected
            ]
            _insert(self.con, "native_price", _NATIVE_COLUMNS, fresh)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return self._native_in_window(batch, window_start, window_end)

    def replace_derived(
        self,
        batch: PriceBatch,
        logical_id: str,
        snapshot: Snapshot,
        *,
        status: str,
        coverage_rows: list[dict[str, Any]],
        gap_rows: list[dict[str, Any]],
        hourly_rows: list[dict[str, Any]],
        observed: int,
        expected: int,
        missing: int,
        nulls: int,
        error: str,
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        zone_marks = ", ".join(["?"] * len(batch.zones))
        zone_params = list(batch.zones)
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.execute(
                f"""
                DELETE FROM coverage_day
                WHERE source_dataset = ?
                  AND price_area IN ({zone_marks})
                  AND local_day >= ?
                  AND local_day < ?
                """,
                [batch.dataset, *zone_params, batch.local_start, batch.local_end],
            )
            self.con.execute(
                f"""
                DELETE FROM coverage_gap
                WHERE source_dataset = ?
                  AND price_area IN ({zone_marks})
                  AND local_day >= ?
                  AND local_day < ?
                """,
                [batch.dataset, *zone_params, batch.local_start, batch.local_end],
            )
            self.con.execute(
                f"""
                DELETE FROM neighbour_hour_eur
                WHERE price_area IN ({zone_marks})
                  AND hour_utc >= ?
                  AND hour_utc < ?
                """,
                [*zone_params, window_start, window_end],
            )
            _insert(self.con, "coverage_day", _COVERAGE_COLUMNS, coverage_rows)
            _insert(self.con, "coverage_gap", _GAP_COLUMNS, gap_rows)
            _insert(self.con, "neighbour_hour_eur", _HOURLY_COLUMNS, hourly_rows)
            self._upsert_run(
                batch,
                logical_id,
                snapshot_id=snapshot.snapshot_id,
                status=status,
                record_count=snapshot.record_count,
                page_count=_page_count(snapshot),
                snapshot_sha256=snapshot.sha256,
                observed=observed,
                expected=expected,
                missing=missing,
                nulls=nulls,
                error=error,
                request_started_at=snapshot.request_started_at,
                retrieved_at=snapshot.retrieved_at,
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def mark_attempt(
        self,
        batch: PriceBatch,
        logical_id: str,
        *,
        status: str,
        error: str,
        updated_at: datetime,
    ) -> None:
        """Record a failure without clearing prices already stored."""

        current = self.status(logical_id)
        if current == "complete":
            return
        if current == "partial" and status == "failed":
            status = "partial"
        observed, expected, missing, nulls = self.run_counts(logical_id)
        prior = self.con.execute(
            """
            SELECT snapshot_id, snapshot_sha256, record_count, page_count,
                   request_started_at, retrieved_at
            FROM batch_run WHERE batch_id = ?
            """,
            [logical_id],
        ).fetchone()
        if prior is None:
            snapshot_id = ""
            snapshot_sha256 = ""
            record_count = 0
            page_count = 0
            request_started_at = updated_at
            retrieved_at = updated_at
        else:
            snapshot_id = "" if prior[0] is None else str(prior[0])
            snapshot_sha256 = "" if prior[1] is None else str(prior[1])
            record_count = int(prior[2] or 0)
            page_count = int(prior[3] or 0)
            request_started_at = _as_utc(prior[4]) if isinstance(prior[4], datetime) else updated_at
            retrieved_at = _as_utc(prior[5]) if isinstance(prior[5], datetime) else updated_at
        self.con.execute("BEGIN TRANSACTION")
        try:
            self._upsert_run(
                batch,
                logical_id,
                snapshot_id=snapshot_id,
                status=status,
                record_count=record_count,
                page_count=page_count,
                snapshot_sha256=snapshot_sha256,
                observed=observed,
                expected=expected,
                missing=missing,
                nulls=nulls,
                error=error,
                request_started_at=request_started_at,
                retrieved_at=retrieved_at,
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def table_names(self) -> set[str]:
        rows = self.con.execute("SHOW TABLES").fetchall()
        return {str(row[0]) for row in rows}

    def count(self, table: str) -> int:
        row = self.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        if row is None:
            return 0
        return int(row[0])

    def _native_in_window(
        self, batch: PriceBatch, window_start: datetime, window_end: datetime
    ) -> list[dict[str, Any]]:
        zone_marks = ", ".join(["?"] * len(batch.zones))
        rows = self.con.execute(
            f"""
            SELECT delivery_time_utc, local_wall, price_area, price_eur, price_dkk,
                   source_dataset, resolution, batch_id, retrieved_at
            FROM native_price
            WHERE source_dataset = ?
              AND price_area IN ({zone_marks})
              AND delivery_time_utc >= ?
              AND delivery_time_utc < ?
            ORDER BY delivery_time_utc, price_area
            """,
            [batch.dataset, *list(batch.zones), window_start, window_end],
        ).fetchall()
        columns = _NATIVE_COLUMNS
        return [{column: _restore(column, row[index]) for index, column in enumerate(columns)} for row in rows]

    def _upsert_run(
        self,
        batch: PriceBatch,
        logical_id: str,
        *,
        snapshot_id: str,
        status: str,
        record_count: int,
        page_count: int,
        snapshot_sha256: str,
        observed: int,
        expected: int,
        missing: int,
        nulls: int,
        error: str,
        request_started_at: datetime,
        retrieved_at: datetime,
    ) -> None:
        self.con.execute("DELETE FROM batch_run WHERE batch_id = ?", [logical_id])
        self.con.execute(
            """
            INSERT INTO batch_run (
                batch_id, snapshot_id, dataset, local_start, local_end_exclusive, status,
                record_count, page_count, snapshot_sha256, observed_count, expected_count,
                missing_count, null_count, error, request_started_at, retrieved_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                logical_id,
                snapshot_id,
                batch.dataset,
                batch.local_start,
                batch.local_end,
                status,
                record_count,
                page_count,
                snapshot_sha256,
                observed,
                expected,
                missing,
                nulls,
                error,
                request_started_at,
                retrieved_at,
                retrieved_at,
            ],
        )

    def _init_schema(self) -> None:
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS native_price (
                delivery_time_utc TIMESTAMPTZ,
                local_wall VARCHAR,
                price_area VARCHAR,
                price_eur DOUBLE,
                price_dkk DOUBLE,
                source_dataset VARCHAR,
                resolution VARCHAR,
                batch_id VARCHAR,
                retrieved_at TIMESTAMPTZ,
                PRIMARY KEY (delivery_time_utc, price_area, source_dataset)
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS neighbour_hour_eur (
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
            CREATE TABLE IF NOT EXISTS coverage_day (
                local_day DATE,
                price_area VARCHAR,
                source_dataset VARCHAR,
                resolution VARCHAR,
                expected_count INTEGER,
                observed_count INTEGER,
                null_price_count INTEGER,
                missing_count INTEGER,
                batch_id VARCHAR,
                PRIMARY KEY (local_day, price_area, source_dataset)
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS coverage_gap (
                delivery_time_utc TIMESTAMPTZ,
                local_day DATE,
                price_area VARCHAR,
                source_dataset VARCHAR,
                PRIMARY KEY (delivery_time_utc, price_area, source_dataset)
            )
            """
        )
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS batch_run (
                batch_id VARCHAR PRIMARY KEY,
                snapshot_id VARCHAR,
                dataset VARCHAR,
                local_start DATE,
                local_end_exclusive DATE,
                status VARCHAR,
                record_count INTEGER,
                page_count INTEGER,
                snapshot_sha256 VARCHAR,
                observed_count INTEGER,
                expected_count INTEGER,
                missing_count INTEGER,
                null_count INTEGER,
                error VARCHAR,
                request_started_at TIMESTAMPTZ,
                retrieved_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ
            )
            """
        )


def default_root() -> Path:
    return Path("data") / "market_data"


def _refuse_dk1_warehouse(path: Path) -> None:
    if path.name == DK1_WAREHOUSE_NAME or path.resolve().name == DK1_WAREHOUSE_NAME:
        raise ValueError(f"refusing to open the DK1 warehouse at {path}")


def _page_count(snapshot: Snapshot) -> int:
    manifest = json.loads(snapshot.manifest_path.read_text(encoding="utf-8"))
    return int(manifest["page_count"])


def _insert(con: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    placeholders = ", ".join(["?"] * len(columns))
    names = ", ".join(columns)
    payload = [[row.get(column) for column in columns] for row in rows]
    con.executemany(f"INSERT INTO {table} ({names}) VALUES ({placeholders})", payload)


def _fsync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDWR)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _restore(column: str, value: Any) -> Any:
    if value is None:
        return None
    if column in {"delivery_time_utc", "retrieved_at"} and isinstance(value, datetime):
        return _as_utc(value)
    return value


_NATIVE_COLUMNS = (
    "delivery_time_utc",
    "local_wall",
    "price_area",
    "price_eur",
    "price_dkk",
    "source_dataset",
    "resolution",
    "batch_id",
    "retrieved_at",
)
_COVERAGE_COLUMNS = (
    "local_day",
    "price_area",
    "source_dataset",
    "resolution",
    "expected_count",
    "observed_count",
    "null_price_count",
    "missing_count",
    "batch_id",
)
_GAP_COLUMNS = ("delivery_time_utc", "local_day", "price_area", "source_dataset")
_HOURLY_COLUMNS = (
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
