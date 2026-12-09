"""Regression tests for the acquisition-review corrections."""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from dk1_power.weather_data.acquire import IngestConfig, format_progress, ingest
from dk1_power.weather_data.availability import KnownDelay, origin_for
from dk1_power.weather_data.cli import configure_local_dirs, main
from dk1_power.weather_data.coverage import assess_stored_run, coverage
from dk1_power.weather_data.errors import TransferBudgetError
from dk1_power.weather_data.plan import plan_delivery_day
from dk1_power.weather_data.reader import (
    _COUNTER,
    MemoryReader,
    ReadRequest,
    _open_pinned,
    _read_selected,
    synthetic_cube,
)
from dk1_power.weather_data.spec import NATIVE_VARIABLES
from dk1_power.weather_data.store import WeatherLayout, publish_file, read_index

WINTER_DAY = date(2024, 11, 13)


def _cube(planned):
    return synthetic_cube(planned.init_time_utc, planned.lead_hours)


def test_global_arguments_must_precede_the_subcommand(tmp_path: Path) -> None:
    previous = tempfile.tempdir
    try:
        code = main(
            [
                "--output",
                str(tmp_path),
                "--temp",
                str(tmp_path / "tmp"),
                "--cache",
                str(tmp_path / "cache"),
                "plan",
                "--start",
                "2024-11-13",
                "--end",
                "2024-11-13",
            ]
        )
        assert code == 0
        assert Path(tempfile.gettempdir()) == tmp_path / "tmp"
        assert os.environ["XDG_CACHE_HOME"] == str(tmp_path / "cache")
        handle = tempfile.NamedTemporaryFile(delete=False)
        handle.close()
        created = Path(handle.name)
        assert created.parent == tmp_path / "tmp"
        created.unlink()
    finally:
        tempfile.tempdir = previous
    with pytest.raises(SystemExit):
        main(
            [
                "plan",
                "--start",
                "2024-11-13",
                "--end",
                "2024-11-13",
                "--output",
                str(tmp_path),
                "--temp",
                str(tmp_path / "tmp"),
                "--cache",
                str(tmp_path / "cache"),
            ]
        )


def test_snapshot_partial_is_created_in_the_temp_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    planned = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    layout = WeatherLayout(tmp_path / "out", temp=tmp_path / "scratch", cache=tmp_path / "cache")
    seen: list[Path] = []
    real = pq.write_table

    def spy(table, where, **kwargs):  # noqa: ANN001
        seen.append(Path(where))
        real(table, where, **kwargs)

    monkeypatch.setattr("dk1_power.weather_data.store.pq.write_table", spy)
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): _cube(planned)}, bytes_per_run=10)
    ingest((planned,), reader, layout, IngestConfig(budget_bytes=10_000), progress=lambda _line: None)
    partials = [path for path in seen if "regional.parquet.partial" in path.name]
    assert partials
    assert partials[0].parent == layout.temp


def test_publish_does_not_fsync_a_read_only_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flags_seen: dict[int, int] = {}
    real_open = os.open

    def tracking_open(path, flags, *args, **kwargs):  # noqa: ANN001
        fd = real_open(path, flags, *args, **kwargs)
        flags_seen[fd] = flags
        return fd

    def refuse_readonly_fsync(fd: int) -> None:
        if (flags_seen.get(fd, os.O_RDONLY) & os.O_ACCMODE) == os.O_RDONLY:
            raise OSError(22, "Invalid argument")

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "fsync", refuse_readonly_fsync)
    source = tmp_path / "scratch" / "piece.partial"
    source.parent.mkdir()
    source.write_bytes(b"regional")
    publish_file(source, tmp_path / "runs" / "regional.parquet")
    assert (tmp_path / "runs" / "regional.parquet").read_bytes() == b"regional"


def test_progress_line_separates_payload_from_network(tmp_path: Path) -> None:
    planned = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    lines: list[str] = []
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): _cube(planned)}, bytes_per_run=80)
    ingest((planned,), reader, WeatherLayout(tmp_path), IngestConfig(budget_bytes=1000), progress=lines.append)
    assert lines[0].startswith("run 1/1 delivery=2024-11-13 status=stored ")
    assert "payload_mb=0.000" in lines[0]
    assert "network_mb=na" in lines[0]
    assert "budget_remaining_mb=" in lines[0]
    assert "elapsed_s=" in lines[0]
    assert "stored_bytes=" in lines[0]
    sample = format_progress(
        index=2,
        total=10,
        delivery="2024-11-13",
        status="stored",
        payload_bytes=1_500_000,
        network_bytes=2_000_000,
        budget_remaining_bytes=500_000,
        elapsed_seconds=3.2,
        stored_bytes=356622,
    )
    assert "payload_mb=1.500" in sample
    assert "network_mb=2.000" in sample


def test_repeated_failures_consume_the_budget(tmp_path: Path) -> None:
    planned = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    reader = MemoryReader(
        cubes={planned.init_time_utc.isoformat(): _cube(planned)},
        fail_times=10,
        failure_bytes=10,
        bytes_per_run=10,
    )
    report = ingest(
        (planned,),
        reader,
        WeatherLayout(tmp_path),
        IngestConfig(budget_bytes=25, attempts=6, backoff_seconds=0),
        progress=lambda _line: None,
    )
    assert report.stopped_for_budget is True
    assert report.payload_bytes == 20
    assert reader.calls == 3
    assert report.completed == []
    assert list(tmp_path.joinpath("runs").glob("**/*.parquet")) == []


def test_budget_is_checked_between_variables() -> None:
    _COUNTER["bytes"] = 0
    latitude = np.arange(90.0, -90.0 - 1e-9, -0.25)
    longitude = np.arange(-180.0, 180.0, 0.25)
    leads = tuple(range(0, 3))
    loads: list[str] = []

    class Axis:
        def __init__(self, values: np.ndarray) -> None:
            self.values = values

    class Variable:
        def __init__(self, name: str) -> None:
            self.name = name

        @property
        def data(self) -> np.ndarray:
            raise AssertionError("unselected global data was touched")

        @property
        def values(self) -> np.ndarray:
            return np.zeros((len(leads), 15, 18))

        def isel(self, **_kwargs: np.ndarray) -> Variable:
            return self

        def sel(self, **_kwargs: str) -> Variable:
            return self

        def load(self) -> Variable:
            loads.append(self.name)
            _COUNTER["bytes"] += 1000
            return self

        def transpose(self, *_dims: str) -> Variable:
            return self

        dims: tuple[str, ...] = ()
        sizes: dict[str, int] = {}

    dataset = {
        "latitude": Axis(latitude),
        "longitude": Axis(longitude),
        "lead_time": Axis(np.arange(0, 5).astype("timedelta64[h]")),
        **{name: Variable(name) for name in NATIVE_VARIABLES},
    }
    request = ReadRequest(
        init_time_utc=datetime(2024, 11, 12, tzinfo=UTC),
        lead_hours=leads,
        remaining_budget_bytes=2500,
    )
    with pytest.raises(TransferBudgetError):
        _read_selected(dataset, request, payload_at_start=0)
    assert loads == list(NATIVE_VARIABLES[:3])
    _COUNTER["bytes"] = 0


def test_pinned_snapshot_is_the_snapshot_that_is_opened() -> None:
    class Session:
        def __init__(self, snapshot_id: str) -> None:
            self.snapshot_id = snapshot_id
            self.store = {"opened_at": snapshot_id}

    class Repo:
        storage = "prefix: noaa-gfs-forecast/v0.2.7.icechunk\n"

        def lookup_branch(self, _name: str) -> str:
            return "SNAP123"

        def readonly_session(self, *, snapshot_id: str) -> Session:
            return Session(snapshot_id)

        def inspect_snapshot(self, _tip: str) -> dict[str, str]:
            return {"flushed_at": "2026-12-08T23:16:24.078524Z"}

    opened: list[str] = []

    def open_zarr(store):  # noqa: ANN001
        opened.append(store["opened_at"])
        return store

    _dataset, identity = _open_pinned(Repo(), open_zarr)
    assert identity.snapshot_id == "SNAP123"
    assert identity.dataset_version == "v0.2.7"
    assert opened == ["SNAP123"]
    assert identity.archive_written_at_utc == datetime(2026, 12, 8, 23, 16, 24, 78524, tzinfo=UTC)

    class Drift(Repo):
        def readonly_session(self, *, snapshot_id: str) -> Session:
            return Session("OTHER")

    with pytest.raises(Exception, match="recorded snapshot"):
        _open_pinned(Drift(), open_zarr)


def test_run_completion_time_is_not_the_batch_start(tmp_path: Path) -> None:
    planned = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    stamps = iter(
        (
            datetime(2026, 12, 9, 1, 0, tzinfo=UTC),
            datetime(2026, 12, 9, 1, 5, 30, tzinfo=UTC),
        )
    )
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): _cube(planned)}, bytes_per_run=10)
    ingest(
        (planned,),
        reader,
        WeatherLayout(tmp_path),
        IngestConfig(budget_bytes=10_000),
        clock=lambda: next(stamps),
        progress=lambda _line: None,
    )
    stored = read_index(WeatherLayout(tmp_path))[0]
    assert stored.batch_started_at_utc.startswith("2026-12-09T01:00:00")
    assert stored.retrieved_at_utc.startswith("2026-12-09T01:05:30")
    assert stored.published_at_utc == ""
    assert stored.earliest_eligible_at_utc.startswith("2024-11-12T08:00:00")
    assert stored.retrieved_at_utc != stored.batch_started_at_utc


def test_coverage_separates_stored_runs_from_usable_days(tmp_path: Path) -> None:
    winter = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    incomplete_day = date(2022, 12, 1)
    incomplete = replace(plan_delivery_day(incomplete_day), estimated_bytes=100)
    reader = MemoryReader(
        cubes={
            winter.init_time_utc.isoformat(): _cube(winter),
            incomplete.init_time_utc.isoformat(): _cube(incomplete),
        },
        bytes_per_run=10,
    )
    layout = WeatherLayout(tmp_path)
    ingest((winter, incomplete), reader, layout, IngestConfig(budget_bytes=10_000), progress=lambda _line: None)
    report = coverage(layout, WINTER_DAY, WINTER_DAY)
    assert report.stored_days == 1
    assert report.usable_days == 1
    later = coverage(layout, incomplete_day, incomplete_day)
    assert later.stored_days == 1
    assert later.usable_days == 0
    assert later.unusable_days == ("2022-12-01:source_incomplete",)
    delayed = plan_delivery_day(
        WINTER_DAY,
        (KnownDelay(winter.init_time_utc, origin_for(WINTER_DAY) + timedelta(hours=1), "late"),),
    )
    assert delayed.role == "fallback_12utc_d_minus_2"
    assert assess_stored_run(layout, delayed) == "role_mismatch"
    winter_path = next(
        path for path in layout.root.joinpath("runs").rglob("regional.parquet") if "20241112" in str(path)
    )
    winter_path.write_bytes(winter_path.read_bytes() + b"tamper")
    tampered = coverage(layout, WINTER_DAY, WINTER_DAY)
    assert tampered.stored_days == 0
    assert tampered.usable_days == 0
    assert tampered.unusable_days == ("2024-11-13:checksum_failed",)


def test_missing_delivery_hour_stays_missing(tmp_path: Path) -> None:
    planned = replace(plan_delivery_day(WINTER_DAY), estimated_bytes=100)
    cube = _cube(planned)
    cube.native["temperature_2m"][23] = np.nan
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): cube}, bytes_per_run=10)
    layout = WeatherLayout(tmp_path)
    ingest((planned,), reader, layout, IngestConfig(budget_bytes=10_000), progress=lambda _line: None)
    assert assess_stored_run(layout, planned) == "missing_observations"
    stored = read_index(layout)[0]
    table = pq.read_table(stored.path, columns=["lead_hours", "temperature_2m"])
    lead = np.asarray(table.column("lead_hours").to_numpy(zero_copy_only=False))
    values = np.asarray(table.column("temperature_2m").to_numpy(zero_copy_only=False), dtype=np.float64)
    assert np.isnan(values[lead == 23]).all()


def test_configure_local_dirs_moves_tempfile(tmp_path: Path) -> None:
    previous = tempfile.tempdir
    try:
        configure_local_dirs(tmp_path / "tmp", tmp_path / "cache")
        assert (tmp_path / "tmp").is_dir()
        assert (tmp_path / "cache").is_dir()
        assert Path(tempfile.gettempdir()) == tmp_path / "tmp"
    finally:
        tempfile.tempdir = previous
