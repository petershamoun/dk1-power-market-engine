"""Partitioned regional snapshots and a run index.

One Parquet file holds one initialisation. Cells and hours are rows in that
file, not separate files. The market warehouse is not opened.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from dk1_power.forecasting.origin import as_utc
from dk1_power.weather_data.cube import RegionalCube
from dk1_power.weather_data.errors import ChecksumError, PartialFileError
from dk1_power.weather_data.radiation import hourly_window, native_window
from dk1_power.weather_data.spec import NATIVE_VARIABLES, UNITS

DERIVED_COLUMNS = (
    "wind_speed_10m",
    "wind_speed_80m",
    "wind_speed_100m",
    "downward_short_wave_radiation_flux_hourly",
)


@dataclass(frozen=True)
class StoredRun:
    delivery_local_date: str
    init_time_utc: str
    role: str
    origin_at_utc: str
    earliest_eligible_at_utc: str
    availability_track: str
    availability_evidence: str
    published_at_utc: str
    batch_started_at_utc: str
    retrieved_at_utc: str
    archive_snapshot_id: str
    archive_written_at_utc: str
    archive_version: str
    dataset_id: str
    lead_start: int
    lead_end: int
    source_incomplete: bool
    status: str
    sha256: str
    nbytes: int
    path: str
    n_negative_hourly_shortwave: int
    n_nan_lead0_shortwave: int


def run_directory_name(init_time_utc: datetime) -> str:
    stamp = as_utc(init_time_utc).strftime("%Y%m%dT%H%MZ")
    return stamp


class WeatherLayout:
    """Directories for snapshots, the index, manifests, temp files and cache."""

    def __init__(self, root: Path, *, temp: Path | None = None, cache: Path | None = None) -> None:
        self.root = root
        self.temp = root / "tmp" if temp is None else temp
        self.cache = root / "cache" if cache is None else cache
        self.runs = root / "runs"
        self.index_path = root / "index" / "runs.parquet"
        self.manifests = root / "manifests"

    def ensure(self) -> None:
        for path in (self.root, self.temp, self.cache, self.runs, self.index_path.parent, self.manifests):
            path.mkdir(parents=True, exist_ok=True)
        self.clear_partials()

    def clear_partials(self) -> int:
        removed = 0
        for folder in (self.runs, self.index_path.parent, self.manifests, self.temp):
            if not folder.exists():
                continue
            for partial in folder.rglob("*.partial"):
                partial.unlink()
                removed += 1
        return removed

    def snapshot_path(self, init_time_utc: datetime) -> Path:
        return self.runs / run_directory_name(init_time_utc) / "regional.parquet"


def write_snapshot(
    layout: WeatherLayout,
    cube: RegionalCube,
    record: StoredRun,
) -> StoredRun:
    """Write a snapshot atomically. A failure leaves no published Parquet file."""

    negative, lead0_nan = negative_and_lead0_counts(cube)
    record = StoredRun(
        **{
            **asdict(record),
            "n_negative_hourly_shortwave": negative,
            "n_nan_lead0_shortwave": lead0_nan,
        }
    )
    final = layout.snapshot_path(cube.init_time_utc)
    final.parent.mkdir(parents=True, exist_ok=True)
    partial = _temporary(layout, final)
    try:
        table = _snapshot_table(cube, record)
        pq.write_table(table, partial, compression="zstd")
        digest = sha256_file(partial)
        size = partial.stat().st_size
        publish_file(partial, final)
    except Exception as exc:
        partial.unlink(missing_ok=True)
        raise PartialFileError(str(exc)) from exc
    stored = StoredRun(**{**asdict(record), "sha256": digest, "nbytes": size, "path": str(final)})
    # The sidecar is written before the index. A crash between them leaves a
    # checksummed file that the next run can adopt without downloading again.
    _write_sidecar(layout, final.parent / "regional.meta.json", stored)
    _upsert_index(layout, stored)
    return stored


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_index(layout: WeatherLayout) -> list[StoredRun]:
    if not layout.index_path.exists():
        return []
    table = pq.read_table(layout.index_path)
    rows = table.to_pylist()
    return [StoredRun(**row) for row in rows]


def find_run(layout: WeatherLayout, init_time_utc: datetime) -> StoredRun | None:
    key = as_utc(init_time_utc).isoformat()
    for row in read_index(layout):
        if row.init_time_utc == key and row.status == "complete":
            return row
    return adopt_sidecar(layout, init_time_utc)


def adopt_sidecar(layout: WeatherLayout, init_time_utc: datetime) -> StoredRun | None:
    """Publish an already checksummed snapshot that never reached the index."""

    final = layout.snapshot_path(init_time_utc)
    sidecar = final.parent / "regional.meta.json"
    if not final.exists() or not sidecar.exists():
        return None
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    record = StoredRun(**payload)
    digest = sha256_file(final)
    if digest != record.sha256 or record.init_time_utc != as_utc(init_time_utc).isoformat():
        raise ChecksumError(f"sidecar does not match {final}")
    _upsert_index(layout, record)
    return record


def verify_snapshot(layout: WeatherLayout, record: StoredRun) -> None:
    path = Path(record.path)
    if not path.exists():
        raise ChecksumError(f"missing snapshot {path}")
    digest = sha256_file(path)
    if digest != record.sha256:
        raise ChecksumError(f"checksum mismatch for {path}")


def read_snapshot(path: Path) -> pa.Table:
    return pq.read_table(path)


def publish_file(temporary: Path, final: Path) -> None:
    """Publish ``temporary`` as ``final``.

    ``os.replace`` is the publication. This function does not ``os.fsync`` a
    descriptor opened read-only: Windows returns ``EINVAL`` for that call.
    A cross-drive replace is copied onto the destination volume first, still
    without a read-only fsync.
    """

    final.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(temporary, final)
        return
    except OSError as exc:
        if not _cross_device(exc):
            raise
    staged = final.with_name(final.name + ".partial")
    shutil.copyfile(temporary, staged)
    os.replace(staged, final)
    temporary.unlink(missing_ok=True)


def _cross_device(exc: OSError) -> bool:
    if exc.errno == errno.EXDEV:
        return True
    return getattr(exc, "winerror", None) == 17


def _temporary(layout: WeatherLayout, final: Path) -> Path:
    layout.temp.mkdir(parents=True, exist_ok=True)
    return layout.temp / f"{final.parent.name}-{final.name}.partial"


def write_manifest(layout: WeatherLayout, batch_id: str, payload: dict) -> Path:
    layout.manifests.mkdir(parents=True, exist_ok=True)
    path = layout.manifests / f"{batch_id}.json"
    _write_text(layout, path, json.dumps(payload, indent=2, sort_keys=True))
    return path


def _write_sidecar(layout: WeatherLayout, path: Path, record: StoredRun) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_text(layout, path, json.dumps(asdict(record), indent=2, sort_keys=True))


def _write_text(layout: WeatherLayout, final: Path, text: str) -> None:
    temporary = _temporary(layout, final)
    temporary.write_text(text, encoding="utf-8")
    try:
        publish_file(temporary, final)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _upsert_index(layout: WeatherLayout, record: StoredRun) -> None:
    rows = [row for row in read_index(layout) if row.init_time_utc != record.init_time_utc]
    rows.append(record)
    rows.sort(key=lambda item: item.init_time_utc)
    table = pa.Table.from_pylist([asdict(row) for row in rows])
    partial = _temporary(layout, layout.index_path)
    try:
        pq.write_table(table, partial, compression="zstd")
        publish_file(partial, layout.index_path)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def _snapshot_table(cube: RegionalCube, record: StoredRun) -> pa.Table:
    hourly = cube.hourly_shortwave()
    speeds = {metres: cube.wind_speed(metres) for metres in (10, 80, 100)}
    lat = cube.latitude
    lon = cube.longitude
    rows_lat: list[float] = []
    rows_lon: list[float] = []
    rows_lead: list[int] = []
    rows_valid: list[datetime] = []
    native_columns = {name: [] for name in NATIVE_VARIABLES}
    derived = {name: [] for name in DERIVED_COLUMNS}
    hourly_start: list[datetime | None] = []
    hourly_end: list[datetime | None] = []
    shortwave_start: list[datetime | None] = []
    shortwave_end: list[datetime | None] = []
    cloud_start: list[datetime | None] = []
    cloud_end: list[datetime | None] = []
    negative = 0
    lead0_nan = 0
    for lead_index, lead in enumerate(cube.lead_hours):
        valid = cube.valid_time(lead)
        hour_window = hourly_window(cube.init_time_utc, lead)
        wave_window = native_window(cube.init_time_utc, lead)
        cloud_window = native_window(cube.init_time_utc, lead)
        for i, latitude in enumerate(lat):
            for j, longitude in enumerate(lon):
                rows_lat.append(float(latitude))
                rows_lon.append(float(longitude))
                rows_lead.append(int(lead))
                rows_valid.append(valid)
                for name in NATIVE_VARIABLES:
                    native_columns[name].append(float(cube.native[name][lead_index, i, j]))
                derived["wind_speed_10m"].append(float(speeds[10][lead_index, i, j]))
                derived["wind_speed_80m"].append(float(speeds[80][lead_index, i, j]))
                derived["wind_speed_100m"].append(float(speeds[100][lead_index, i, j]))
                hourly_value = float(hourly[lead_index, i, j])
                derived["downward_short_wave_radiation_flux_hourly"].append(hourly_value)
                if lead == 0 and not np.isfinite(
                    cube.native["downward_short_wave_radiation_flux_surface"][lead_index, i, j]
                ):
                    lead0_nan += 1
                if np.isfinite(hourly_value) and hourly_value < 0:
                    negative += 1
                if hour_window is None:
                    hourly_start.append(None)
                    hourly_end.append(None)
                else:
                    hourly_start.append(hour_window[0])
                    hourly_end.append(hour_window[1])
                if wave_window is None:
                    shortwave_start.append(None)
                    shortwave_end.append(None)
                else:
                    shortwave_start.append(wave_window[0])
                    shortwave_end.append(wave_window[1])
                if cloud_window is None:
                    cloud_start.append(None)
                    cloud_end.append(None)
                else:
                    cloud_start.append(cloud_window[0])
                    cloud_end.append(cloud_window[1])
    columns: dict[str, pa.Array] = {
        "latitude": pa.array(rows_lat, type=pa.float64()),
        "longitude": pa.array(rows_lon, type=pa.float64()),
        "lead_hours": pa.array(rows_lead, type=pa.int16()),
        "valid_time_utc": pa.array(rows_valid, type=pa.timestamp("us", tz="UTC")),
        "shortwave_hourly_interval_start_utc": pa.array(hourly_start, type=pa.timestamp("us", tz="UTC")),
        "shortwave_hourly_interval_end_utc": pa.array(hourly_end, type=pa.timestamp("us", tz="UTC")),
        "shortwave_native_interval_start_utc": pa.array(shortwave_start, type=pa.timestamp("us", tz="UTC")),
        "shortwave_native_interval_end_utc": pa.array(shortwave_end, type=pa.timestamp("us", tz="UTC")),
        "cloud_native_interval_start_utc": pa.array(cloud_start, type=pa.timestamp("us", tz="UTC")),
        "cloud_native_interval_end_utc": pa.array(cloud_end, type=pa.timestamp("us", tz="UTC")),
    }
    for name in NATIVE_VARIABLES:
        columns[name] = pa.array(native_columns[name], type=pa.float32())
    for name in DERIVED_COLUMNS:
        columns[name] = pa.array(derived[name], type=pa.float32())
    metadata = {
        b"dk1.units": json.dumps(UNITS).encode(),
        b"dk1.availability_track": record.availability_track.encode(),
        b"dk1.availability_evidence": record.availability_evidence.encode(),
        b"dk1.published_at_utc": b"",
        b"dk1.archive_snapshot_id": record.archive_snapshot_id.encode(),
        b"dk1.archive_written_at_utc": record.archive_written_at_utc.encode(),
        b"dk1.n_negative_hourly_shortwave": str(negative).encode(),
        b"dk1.n_nan_lead0_shortwave": str(lead0_nan).encode(),
    }
    table = pa.table(columns)
    return table.replace_schema_metadata(metadata)


def negative_and_lead0_counts(cube: RegionalCube) -> tuple[int, int]:
    hourly = cube.hourly_shortwave()
    negative = int(np.sum(np.isfinite(hourly) & (hourly < 0)))
    lead0 = cube.native["downward_short_wave_radiation_flux_surface"][0]
    missing = int(np.sum(~np.isfinite(lead0))) if cube.lead_hours[0] == 0 else 0
    return negative, missing
