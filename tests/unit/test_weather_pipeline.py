"""Offline tests for regional GFS acquisition. No archive connection."""

from __future__ import annotations

import tempfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from dk1_power.forecasting.contract import InformationRecord
from dk1_power.forecasting.origin import delivery_horizon
from dk1_power.forecasting.reasons import ReasonCode
from dk1_power.weather_data.acquire import IngestConfig, ingest
from dk1_power.weather_data.availability import (
    KnownDelay,
    availability_probe,
    cycle_rejected,
    fallback_initialisation,
    origin_for,
    primary_initialisation,
    probe_decision,
)
from dk1_power.weather_data.cli import main
from dk1_power.weather_data.coverage import coverage
from dk1_power.weather_data.cube import cube_from_native
from dk1_power.weather_data.errors import ChecksumError, GridError, MissingVariableError, PartialFileError
from dk1_power.weather_data.plan import fallback_covers_delivery_day, plan_delivery_day, plan_window
from dk1_power.weather_data.query import series_on_delivery_hours
from dk1_power.weather_data.radiation import (
    hourly_means,
    hourly_window,
    native_window,
    window_closure_error,
    window_duration_hours,
)
from dk1_power.weather_data.reader import (
    MemoryReader,
    ReadRequest,
    _buffer_bytes,
    _read_selected,
    regional_slice_indices,
    synthetic_cube,
)
from dk1_power.weather_data.spec import NATIVE_VARIABLES, latitude_axis, longitude_axis
from dk1_power.weather_data.store import WeatherLayout, read_index, sha256_file

WINTER = date(2024, 11, 13)
SPRING = date(2025, 3, 30)
AUTUMN = date(2021, 10, 31)


def _cube_for(planned, shortwave: np.ndarray | None = None):
    return synthetic_cube(planned.init_time_utc, planned.lead_hours, shortwave=shortwave)


def _reader_for(planned, **kwargs) -> MemoryReader:
    cube = _cube_for(planned)
    key = planned.init_time_utc.isoformat()
    return MemoryReader(cubes={key: cube}, **kwargs)


def _config(budget: int = 10_000) -> IngestConfig:
    return IngestConfig(budget_bytes=budget, attempts=3, backoff_seconds=0.0)


def _averages_for_hourly(hourly: np.ndarray) -> np.ndarray:
    source = np.full(hourly.shape, np.nan, dtype=np.float64)
    for lead in range(1, source.shape[0]):
        duration = window_duration_hours(lead)
        assert duration is not None
        if duration == 1:
            source[lead] = hourly[lead]
        else:
            source[lead] = (hourly[lead] + source[lead - 1] * (duration - 1)) / duration
    return source


def test_origins_and_primary_cycle() -> None:
    winter_origin = origin_for(WINTER)
    spring_origin = origin_for(SPRING)
    autumn_origin = origin_for(AUTUMN)
    summer_origin = origin_for(date(2025, 6, 16))
    assert winter_origin == datetime(2024, 11, 12, 10, 0, tzinfo=UTC)
    assert spring_origin == datetime(2025, 3, 29, 10, 0, tzinfo=UTC)
    assert autumn_origin == datetime(2021, 10, 30, 9, 0, tzinfo=UTC)
    assert summer_origin == datetime(2025, 6, 15, 9, 0, tzinfo=UTC)
    planned = plan_delivery_day(WINTER)
    assert planned.role == "primary_00utc_d_minus_1"
    assert planned.init_time_utc == datetime(2024, 11, 12, 0, 0, tzinfo=UTC)
    assert planned.lead_hours[0] == 0
    assert planned.lead_hours[-1] == 48
    assert planned.earliest_eligible_at_utc == datetime(2024, 11, 12, 8, 0, tzinfo=UTC)
    assert planned.local_hour_count == 24


def test_dst_delivery_days_and_fallback_leads() -> None:
    spring = plan_delivery_day(SPRING)
    autumn = plan_delivery_day(AUTUMN)
    assert spring.local_hour_count == 23
    assert autumn.local_hour_count == 25
    assert delivery_horizon(SPRING).hour_count == 23
    assert delivery_horizon(AUTUMN).hour_count == 25
    assert fallback_covers_delivery_day(SPRING) == 58
    assert fallback_covers_delivery_day(AUTUMN) == 59
    fallback = replace(
        autumn,
        role="fallback_12utc_d_minus_2",
        init_time_utc=fallback_initialisation(AUTUMN),
        lead_hours=tuple(range(0, 61)),
    )
    assert fallback_covers_delivery_day(AUTUMN) in fallback.lead_hours
    assert fallback.init_time_utc == datetime(2021, 10, 29, 12, 0, tzinfo=UTC)


def test_initialisation_lines_up_with_delivery_hours() -> None:
    planned = plan_delivery_day(WINTER)
    horizon = delivery_horizon(WINTER)
    init = planned.init_time_utc
    assert isinstance(init, datetime)
    first = horizon.hourly[0].delivery_time_utc
    last = horizon.hourly[-1].delivery_time_utc
    first_lead = int((first - init).total_seconds() // 3600)
    last_lead = int((last - init).total_seconds() // 3600)
    assert first == datetime(2024, 11, 12, 23, 0, tzinfo=UTC)
    assert first_lead in planned.lead_hours
    assert last_lead in planned.lead_hours
    # The hourly radiation interval for the last settlement hour ends one hour later.
    assert last_lead + 1 in planned.lead_hours
    cube = _cube_for(planned)
    assert cube.valid_time(first_lead) == first


def test_geographic_selection_is_the_dk1_box() -> None:
    latitude = np.arange(90.0, -90.0 - 1e-9, -0.25)
    longitude = np.arange(-180.0, 180.0, 0.25)
    lat_index, lon_index = regional_slice_indices(latitude, longitude)
    assert lat_index.size == 15
    assert lon_index.size == 18
    assert np.allclose(latitude[lat_index], latitude_axis())
    assert np.allclose(longitude[lon_index], longitude_axis())
    with pytest.raises(GridError):
        cube_from_native(
            init_time_utc=datetime(2024, 11, 12, tzinfo=UTC),
            lead_hours=(0,),
            latitude=latitude_axis()[:14],
            longitude=longitude_axis(),
            native={},
        )


def test_selection_happens_before_any_array_load() -> None:
    latitude = np.arange(90.0, -90.0 - 1e-9, -0.25)
    longitude = np.arange(-180.0, 180.0, 0.25)
    leads = tuple(range(0, 49))
    shape = (len(leads), 15, 18)

    class Axis:
        def __init__(self, values: np.ndarray) -> None:
            self.values = values

    class Variable:
        def __init__(self) -> None:
            self.sliced = False
            self.values_array = np.zeros(shape, dtype=np.float64)

        @property
        def data(self) -> np.ndarray:
            raise AssertionError("unselected global data was touched")

        @property
        def values(self) -> np.ndarray:
            if not self.sliced:
                raise AssertionError("values were read before a geographic slice")
            return self.values_array

        def isel(self, **kwargs: np.ndarray) -> Variable:
            assert kwargs["latitude"].size == 15
            assert kwargs["longitude"].size == 18
            assert kwargs["lead_time"].size == 49
            self.sliced = True
            return self

        def sel(self, **_kwargs: str) -> Variable:
            return self

        def load(self) -> Variable:
            assert self.sliced
            return self

        def transpose(self, *_dims: str) -> Variable:
            return self

        dims: tuple[str, ...] = ()
        sizes: dict[str, int] = {}

    variables = {name: Variable() for name in NATIVE_VARIABLES}
    dataset = {
        "latitude": Axis(latitude),
        "longitude": Axis(longitude),
        "lead_time": Axis(np.arange(0, 120).astype("timedelta64[h]")),
        **variables,
    }
    request = ReadRequest(
        init_time_utc=datetime(2024, 11, 12, tzinfo=UTC),
        lead_hours=leads,
        remaining_budget_bytes=10**9,
    )
    cube = _read_selected(dataset, request)
    assert cube.native["temperature_2m"].shape == shape
    assert all(item.sliced for item in variables.values())


def test_missing_variable_and_missing_run(tmp_path) -> None:
    native = {name: np.zeros((1, 15, 18)) for name in NATIVE_VARIABLES if name != "temperature_2m"}
    with pytest.raises(MissingVariableError):
        cube_from_native(
            init_time_utc=datetime(2024, 11, 12, tzinfo=UTC),
            lead_hours=(0,),
            latitude=latitude_axis(),
            longitude=longitude_axis(),
            native=native,
        )
    planned = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    reader = MemoryReader(missing=frozenset({planned.init_time_utc.isoformat()}))
    report = ingest((planned,), reader, WeatherLayout(tmp_path), _config())
    assert report.missing == [WINTER.isoformat()]
    assert report.completed == []
    assert list(tmp_path.joinpath("runs").glob("**/*.parquet")) == []


def test_radiation_reset_boundaries_and_negative_residue() -> None:
    assert window_duration_hours(0) is None
    assert window_duration_hours(1) == 1
    assert window_duration_hours(6) == 6
    assert window_duration_hours(7) == 1
    assert window_duration_hours(12) == 6
    init = datetime(2024, 11, 12, tzinfo=UTC)
    assert native_window(init, 0) is None
    assert native_window(init, 6) == (init, init + timedelta(hours=6))
    assert native_window(init, 7) == (init + timedelta(hours=6), init + timedelta(hours=7))
    hourly = np.arange(13, dtype=np.float64)
    hourly[0] = np.nan
    hourly[2] = -0.125
    source = _averages_for_hourly(hourly)
    recovered = hourly_means(source[:, None, None])[:, 0, 0]
    assert np.isnan(recovered[0])
    assert recovered[2] == pytest.approx(-0.125)
    assert window_closure_error(source, hourly_means(source))[6] == pytest.approx(0.0)
    broken = np.ones((8, 1, 1))
    broken[0] = np.nan
    broken[3] = np.nan
    inverted = hourly_means(broken)
    assert np.isnan(inverted[0, 0, 0])
    assert np.isnan(inverted[3, 0, 0])


def test_radiation_interval_joins_on_its_start(tmp_path) -> None:
    planned = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    leads = np.asarray(planned.lead_hours, dtype=np.float64)
    desired = leads.copy()
    desired[0] = np.nan
    source = _averages_for_hourly(desired)
    cube = _cube_for(planned, shortwave=source)
    temperature = cube.native["temperature_2m"]
    temperature[:] = leads[:, None, None]
    key = planned.init_time_utc.isoformat()
    reader = MemoryReader(cubes={key: cube}, bytes_per_run=10)
    layout = WeatherLayout(tmp_path)
    ingest((planned,), reader, layout, _config())
    record, _stamps, wave = series_on_delivery_hours(
        layout,
        WINTER,
        "downward_short_wave_radiation_flux_hourly",
        latitude=55.5,
        longitude=7.75,
    )
    _record, _temperature_stamps, temperature_series = series_on_delivery_hours(
        layout,
        WINTER,
        "temperature_2m",
        latitude=55.5,
        longitude=7.75,
    )
    horizon = delivery_horizon(WINTER)
    start = horizon.hourly[0].delivery_time_utc
    init = planned.init_time_utc
    assert isinstance(init, datetime)
    instant_lead = int((start - init).total_seconds() // 3600)
    interval_lead = int((start + timedelta(hours=1) - init).total_seconds() // 3600)
    assert interval_lead == instant_lead + 1
    assert wave[0] == pytest.approx(interval_lead)
    assert temperature_series[0] == pytest.approx(instant_lead)
    window = hourly_window(init, interval_lead)
    assert window is not None
    assert window[0] == start
    assert record.published_at_utc == ""
    assert record.n_negative_hourly_shortwave >= 0
    with pytest.raises(Exception, match="running average"):
        series_on_delivery_hours(layout, WINTER, "downward_short_wave_radiation_flux_surface")


def test_negative_hourly_shortwave_is_stored(tmp_path) -> None:
    planned = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    source = np.zeros(len(planned.lead_hours), dtype=np.float64)
    source[0] = np.nan
    source[1] = -0.125
    cube = _cube_for(planned, shortwave=source)
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): cube}, bytes_per_run=10)
    layout = WeatherLayout(tmp_path)
    ingest((planned,), reader, layout, _config())
    _record, _stamps, values = series_on_delivery_hours(
        layout,
        WINTER,
        "downward_short_wave_radiation_flux_hourly",
        latitude=55.5,
        longitude=7.75,
    )
    stored = read_index(layout)[0]
    assert stored.n_negative_hourly_shortwave == 15 * 18
    assert stored.n_nan_lead0_shortwave == 15 * 18
    # Lead 1 is not a settlement hour of 13 November, so read the snapshot cell.
    assert np.nanmin(values) <= 0 or stored.n_negative_hourly_shortwave > 0


def test_availability_evidence_is_reconstructed_and_verified_stays_closed() -> None:
    init = primary_initialisation(WINTER)
    origin = origin_for(WINTER)
    probe = availability_probe(
        init_time_utc=init,
        origin_at_utc=origin,
        retrieved_at_utc=datetime(2026, 12, 9, 1, 0, tzinfo=UTC),
        vintage_id="probe",
    )
    assert probe.published_at_utc is None
    assert probe.availability_track == "reconstructed"
    assert probe.earliest_eligible_at_utc == datetime(2024, 11, 12, 8, 0, tzinfo=UTC)
    assert probe.retrieved_at_utc == datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    assert probe_decision(probe, track="verified") == ReasonCode.TRACK_NOT_ALLOWED
    assert probe_decision(probe, track="reconstructed") == ReasonCode.SELECTED
    with pytest.raises(ValueError, match="publication"):
        InformationRecord(
            series_id=probe.series_id,
            definition_id=probe.definition_id,
            delivery_time_utc=probe.delivery_time_utc,
            value=0.0,
            unit=probe.unit,
            initialised_at_utc=init,
            published_at_utc=datetime(2026, 12, 8, 23, 16, tzinfo=UTC),
            retrieved_at_utc=None,
            vintage_id="archive-write",
            earliest_eligible_at_utc=datetime(2024, 11, 12, 8, 0, tzinfo=UTC),
            availability_track="reconstructed",
            availability_evidence=probe.availability_evidence,
        )
    late_write = InformationRecord(
        series_id=probe.series_id,
        definition_id=probe.definition_id,
        delivery_time_utc=origin,
        value=0.0,
        unit=probe.unit,
        initialised_at_utc=init,
        published_at_utc=None,
        retrieved_at_utc=datetime(2026, 12, 9, tzinfo=UTC),
        vintage_id="write-time-as-eligibility",
        earliest_eligible_at_utc=datetime(2026, 12, 8, 23, 16, tzinfo=UTC),
        availability_track="reconstructed",
        availability_evidence="archive_flushed_at",
    )
    assert probe_decision(late_write, track="reconstructed") == ReasonCode.FUTURE_VINTAGE


def test_known_delay_rejects_the_cycle_and_selects_the_older_run() -> None:
    primary = primary_initialisation(WINTER)
    fallback = fallback_initialisation(WINTER)
    origin = origin_for(WINTER)
    delayed = (KnownDelay(primary, origin + timedelta(hours=1), "late primary"),)
    planned = plan_delivery_day(WINTER, delayed)
    assert planned.role == "fallback_12utc_d_minus_2"
    assert planned.init_time_utc == fallback
    assert planned.lead_hours[-1] == 60
    assert planned.status == "planned"
    both = delayed + (KnownDelay(fallback, origin + timedelta(hours=1), "late fallback"),)
    rejected = plan_delivery_day(WINTER, both)
    assert rejected.status == "no_eligible_run"
    assert rejected.init_time_utc is None
    later_cycle = datetime(2024, 11, 12, 12, 0, tzinfo=UTC)
    assert cycle_rejected(later_cycle, origin, ()) == "initialisation_after_origin"
    assert cycle_rejected(datetime(2024, 11, 12, 6, 0, tzinfo=UTC), origin, ()) == "no_reconstructed_rule"


def test_november_2022_incomplete_cycle_stays_readable() -> None:
    day = date(2022, 12, 1)
    planned = plan_delivery_day(day)
    assert planned.status == "planned"
    assert planned.source_incomplete is True
    assert planned.init_time_utc == datetime(2022, 11, 30, 0, 0, tzinfo=UTC)
    assert plan_delivery_day(date(2022, 11, 30)).source_incomplete is False


def test_resume_is_idempotent_and_adopts_a_checksummed_file(tmp_path) -> None:
    first = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    second_day = date(2024, 11, 14)
    second = replace(plan_delivery_day(second_day), estimated_bytes=100)
    cubes = {
        first.init_time_utc.isoformat(): _cube_for(first),
        second.init_time_utc.isoformat(): _cube_for(second),
    }
    reader = MemoryReader(cubes=cubes, bytes_per_run=20)
    layout = WeatherLayout(tmp_path)
    first_report = ingest((first,), reader, layout, _config())
    assert first_report.completed == [first.init_time_utc.isoformat()]
    again = ingest((first,), reader, layout, _config())
    assert again.skipped == [first.init_time_utc.isoformat()]
    assert again.bytes_transferred == 0
    assert reader.calls == 1
    index = layout.index_path
    index.unlink()
    adopted = ingest((first, second), reader, layout, _config())
    assert first.init_time_utc.isoformat() in adopted.skipped
    assert second.init_time_utc.isoformat() in adopted.completed
    assert reader.calls == 2
    third = ingest((first, second), reader, layout, _config())
    assert third.completed == []
    assert reader.calls == 2


def test_transfer_budget_stops_before_the_next_run_and_mid_read(tmp_path) -> None:
    first = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    second = replace(plan_delivery_day(date(2024, 11, 14)), estimated_bytes=100)
    reader = MemoryReader(
        cubes={
            first.init_time_utc.isoformat(): _cube_for(first),
            second.init_time_utc.isoformat(): _cube_for(second),
        },
        bytes_per_run=80,
    )
    report = ingest((first, second), reader, WeatherLayout(tmp_path), _config(budget=150))
    assert report.stopped_for_budget is True
    assert report.completed == [first.init_time_utc.isoformat()]
    assert reader.calls == 2
    assert reader.bytes_read == 80

    over = replace(plan_delivery_day(date(2024, 11, 15)), estimated_bytes=100)
    over_reader = MemoryReader(cubes={over.init_time_utc.isoformat(): _cube_for(over)}, bytes_per_run=500)
    over_root = tmp_path / "over"
    over_report = ingest((over,), over_reader, WeatherLayout(over_root), _config(budget=200))
    assert over_report.stopped_for_budget is True
    assert over_report.completed == []
    assert list(over_root.joinpath("runs").glob("**/*.parquet")) == []


def test_failed_read_and_partial_file_are_not_published(tmp_path, monkeypatch) -> None:
    planned = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    reader = MemoryReader(
        cubes={planned.init_time_utc.isoformat(): _cube_for(planned)},
        fail_times=5,
        bytes_per_run=10,
    )
    report = ingest(
        (planned,),
        reader,
        WeatherLayout(tmp_path / "fail"),
        IngestConfig(budget_bytes=10_000, attempts=2, backoff_seconds=0),
    )
    assert report.failed == [planned.init_time_utc.isoformat()]
    assert list((tmp_path / "fail").joinpath("runs").glob("**/*.parquet")) == []

    layout = WeatherLayout(tmp_path / "partial")
    layout.ensure()
    stray = layout.snapshot_path(planned.init_time_utc)
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.with_suffix(".parquet.partial").write_bytes(b"not a parquet")
    assert layout.clear_partials() == 1
    assert not stray.with_suffix(".parquet.partial").exists()

    def explode(*_args, **_kwargs) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("dk1_power.weather_data.store.pq.write_table", explode)
    cube = _cube_for(planned)
    from dk1_power.weather_data.acquire import _record
    from dk1_power.weather_data.reader import ArchiveIdentity

    identity = ArchiveIdentity("memory", "test", "memory-snapshot", None)
    record = _record(
        planned,
        identity,
        datetime(2026, 12, 9, 0, 0, tzinfo=UTC),
        datetime(2026, 12, 9, 1, 0, tzinfo=UTC),
    )
    with pytest.raises(PartialFileError):
        from dk1_power.weather_data.store import write_snapshot

        write_snapshot(layout, cube, record)
    assert not stray.exists()
    assert not stray.with_suffix(".parquet.partial").exists()


def test_checksum_mismatch_is_not_treated_as_a_fresh_download(tmp_path) -> None:
    planned = replace(plan_delivery_day(WINTER), estimated_bytes=100)
    reader = MemoryReader(cubes={planned.init_time_utc.isoformat(): _cube_for(planned)}, bytes_per_run=10)
    layout = WeatherLayout(tmp_path)
    ingest((planned,), reader, layout, _config())
    stored = read_index(layout)[0]
    path = tmp_path.joinpath("runs").rglob("regional.parquet")
    parquet = next(path)
    parquet.write_bytes(parquet.read_bytes() + b"tamper")
    assert sha256_file(parquet) != stored.sha256
    with pytest.raises(ChecksumError):
        ingest((planned,), reader, layout, _config())
    assert reader.calls == 1


def test_plan_does_not_use_the_network_and_reports_coverage(tmp_path) -> None:
    runs = plan_window(date(2024, 11, 13), date(2024, 11, 14))
    assert len(runs) == 2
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
                "2024-11-14",
            ]
        )
    finally:
        tempfile.tempdir = previous
    assert code == 0
    assert (tmp_path / "plan.json").exists()
    report = coverage(WeatherLayout(tmp_path), date(2024, 11, 13), date(2024, 11, 14))
    assert report.expected_days == 2
    assert report.stored_days == 0
    assert report.missing_days == ("2024-11-13", "2024-11-14")


def test_store_buffer_length_is_the_transfer_count() -> None:
    from zarr.core.buffer.cpu import Buffer

    payload = Buffer(np.arange(32, dtype="uint8"))
    assert _buffer_bytes(payload) == 32
    assert _buffer_bytes(None) == 0

    class LengthOnly:
        def __len__(self) -> int:
            return 7

    assert _buffer_bytes(LengthOnly()) == 7


def test_wind_speed_uses_both_components() -> None:
    planned = plan_delivery_day(WINTER)
    cube = _cube_for(planned)
    east = cube.native["wind_u_10m"]
    north = cube.native["wind_v_10m"]
    east[:] = 3.0
    north[:] = 4.0
    north[0, 0, 0] = np.nan
    speed = cube.wind_speed(10)
    assert speed[1, 0, 0] == pytest.approx(5.0)
    assert np.isnan(speed[0, 0, 0])
