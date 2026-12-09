"""Archive readers.

The live reader selects initialisation, leads, latitude and longitude before
it loads any array. Tests use ``MemoryReader`` and never open the catalog.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

import numpy as np

from dk1_power.forecasting.origin import as_utc
from dk1_power.weather_data.cube import RegionalCube, cube_from_native
from dk1_power.weather_data.errors import (
    MissingVariableError,
    RetryableReadError,
    RunUnavailableError,
    TransferBudgetError,
    WeatherError,
)
from dk1_power.weather_data.spec import NATIVE_VARIABLES, latitude_axis, longitude_axis


@dataclass
class ArchiveIdentity:
    """Identity of the archive tip at retrieval time. Not a publication time."""

    dataset_id: str
    dataset_version: str
    snapshot_id: str
    archive_written_at_utc: datetime | None


@dataclass
class ReadRequest:
    init_time_utc: datetime
    lead_hours: tuple[int, ...]
    remaining_budget_bytes: int


class ForecastReader(Protocol):
    identity: ArchiveIdentity
    bytes_read: int

    def read(self, request: ReadRequest) -> RegionalCube: ...


class MemoryReader:
    """Deterministic reader for tests and for offline planning checks."""

    def __init__(
        self,
        *,
        cubes: dict[str, RegionalCube] | None = None,
        missing: frozenset[str] = frozenset(),
        fail_times: int = 0,
        bytes_per_run: int = 1000,
        failure_bytes: int = 10,
        identity: ArchiveIdentity | None = None,
    ) -> None:
        self._cubes = {} if cubes is None else cubes
        self._missing = missing
        self._failures_left = fail_times
        self._bytes_per_run = bytes_per_run
        self._failure_bytes = failure_bytes
        self.bytes_read = 0
        self.network_bytes: int | None = None
        self.calls = 0
        self.identity = identity or ArchiveIdentity(
            dataset_id="memory",
            dataset_version="test",
            snapshot_id="memory-snapshot",
            archive_written_at_utc=None,
        )

    def read(self, request: ReadRequest) -> RegionalCube:
        self.calls += 1
        key = as_utc(request.init_time_utc).isoformat()
        cost = self._failure_bytes if self._failures_left > 0 else self._bytes_per_run
        if request.remaining_budget_bytes < cost:
            raise TransferBudgetError(f"run needs {cost} bytes and {request.remaining_budget_bytes} remain")
        if self._failures_left > 0:
            self._failures_left -= 1
            self.bytes_read += self._failure_bytes
            raise RetryableReadError(f"transient failure for {key}")
        self.bytes_read += self._bytes_per_run
        if key in self._missing:
            raise RunUnavailableError(f"{key} is not in the archive", init_time_utc=key)
        cube = self._cubes.get(key)
        if cube is None:
            raise RunUnavailableError(f"{key} was not loaded into the memory reader", init_time_utc=key)
        if cube.lead_hours != request.lead_hours:
            raise RunUnavailableError(
                f"{key} leads {cube.lead_hours[:2]}... do not match the request",
                init_time_utc=key,
            )
        return cube


def synthetic_cube(
    init_time_utc: datetime,
    lead_hours: tuple[int, ...],
    *,
    shortwave: np.ndarray | None = None,
    drop: str | None = None,
    latitude: np.ndarray | None = None,
    longitude: np.ndarray | None = None,
) -> RegionalCube:
    """A complete regional cube with simple lead-dependent values."""

    lat = latitude_axis() if latitude is None else latitude
    lon = longitude_axis() if longitude is None else longitude
    shape = (len(lead_hours), lat.size, lon.size)
    native: dict[str, np.ndarray] = {}
    for index, name in enumerate(NATIVE_VARIABLES):
        if name == drop:
            continue
        values = np.full(shape, float(index + 1), dtype=np.float64)
        values += np.asarray(lead_hours, dtype=np.float64)[:, None, None] * 0.01
        radiation = name in {
            "downward_short_wave_radiation_flux_surface",
            "total_cloud_cover_atmosphere",
        }
        if radiation and lead_hours[0] == 0:
            values[0] = np.nan
        native[name] = values
    if shortwave is not None:
        native["downward_short_wave_radiation_flux_surface"] = np.broadcast_to(
            np.asarray(shortwave, dtype=np.float64)[:, None, None], shape
        ).copy()
    if drop is not None:
        raise MissingVariableError(drop)
    return cube_from_native(
        init_time_utc=init_time_utc,
        lead_hours=lead_hours,
        latitude=lat,
        longitude=lon,
        native=native,
    )


class DynamicalReader:
    """Chunked NOAA GFS reader. Selection happens before ``load``."""

    def __init__(self, *, transfer_ledger: list[int] | None = None) -> None:
        self.bytes_read = 0
        self._ledger = [] if transfer_ledger is None else transfer_ledger
        self._network_origin = interface_receive_bytes()
        self.identity = ArchiveIdentity(
            dataset_id="noaa-gfs-forecast",
            dataset_version="",
            snapshot_id="",
            archive_written_at_utc=None,
        )
        self._dataset = None

    @property
    def network_bytes(self) -> int | None:
        current = interface_receive_bytes()
        if current is None or self._network_origin is None:
            return None
        return current - self._network_origin

    def read(self, request: ReadRequest) -> RegionalCube:
        if request.remaining_budget_bytes <= 0:
            raise TransferBudgetError("transfer budget is exhausted")
        before = _install_counter()
        try:
            cube = _read_selected(
                self._dataset_or_open(),
                request,
                payload_at_start=before,
            )
        except WeatherError:
            self.bytes_read += _counter_delta(before)
            raise
        except Exception as exc:
            self.bytes_read += _counter_delta(before)
            if _is_missing(exc):
                raise RunUnavailableError(str(exc), init_time_utc=as_utc(request.init_time_utc).isoformat()) from exc
            raise RetryableReadError(str(exc)) from exc
        transferred = _counter_delta(before)
        self.bytes_read += transferred
        self._ledger.append(transferred)
        if transferred > request.remaining_budget_bytes:
            raise TransferBudgetError(f"read transferred {transferred} bytes, above the remaining budget")
        return cube

    def _dataset_or_open(self):
        if self._dataset is None:
            dataset, identity = open_pinned_forecast()
            self.identity = identity
            self._dataset = dataset
        return self._dataset


def open_pinned_forecast(repo=None, open_zarr=None):  # noqa: ANN001
    """Open GFS at one snapshot and return that same snapshot id.

    ``repo.readonly_session(snapshot_id=...)`` is the read. The branch tip is
    not opened again afterwards, so a later commit cannot change the arrays
    under the recorded id.
    """

    if repo is None or open_zarr is None:
        import dynamical_catalog
        import xarray as xr

        repo = dynamical_catalog.get_repository("noaa-gfs-forecast")

        def open_zarr(store):  # noqa: ANN001
            return xr.open_zarr(store, consolidated=False, chunks=None)

    return _open_pinned(repo, open_zarr)


def _open_pinned(repo, open_zarr):  # noqa: ANN001
    tip = repo.lookup_branch("main")
    snapshot_id = str(tip)
    session = repo.readonly_session(snapshot_id=snapshot_id)
    actual = str(session.snapshot_id)
    if actual != snapshot_id:
        raise WeatherError(f"opened snapshot {actual} but the recorded snapshot is {snapshot_id}")
    info = repo.inspect_snapshot(tip)
    written = _info_field(info, "flushed_at")
    version = _dataset_version(repo)
    written_at = None
    if isinstance(written, str) and written:
        written_at = datetime.fromisoformat(written.replace("Z", "+00:00"))
    identity = ArchiveIdentity(
        dataset_id="noaa-gfs-forecast",
        dataset_version=version,
        snapshot_id=snapshot_id,
        archive_written_at_utc=written_at,
    )
    dataset = open_zarr(session.store)
    return dataset, identity


def _dataset_version(repo) -> str:  # noqa: ANN001
    storage = str(getattr(repo, "storage", ""))
    marker = "noaa-gfs-forecast/"
    if marker in storage and ".icechunk" in storage:
        return storage.split(marker, 1)[1].split(".icechunk", 1)[0].strip("/") or "unknown"
    return "unknown"


def _read_selected(dataset, request: ReadRequest, *, payload_at_start: int | None = None) -> RegionalCube:
    import numpy as np

    latitude = np.asarray(dataset["latitude"].values, dtype=np.float64)
    longitude = np.asarray(dataset["longitude"].values, dtype=np.float64)
    lat_index, lon_index = regional_slice_indices(latitude, longitude)
    if lat_index.size == 0 or lon_index.size == 0:
        raise MissingVariableError("the archive grid does not cover the DK1 box")
    lead_index = _lead_index(dataset, request.lead_hours)
    init = as_utc(request.init_time_utc).strftime("%Y-%m-%dT%H:%M:%S")
    native: dict[str, np.ndarray] = {}
    started = _COUNTER["bytes"] if payload_at_start is None else payload_at_start
    for name in NATIVE_VARIABLES:
        _require_budget(started, request.remaining_budget_bytes)
        if name not in dataset:
            raise MissingVariableError(name)
        variable = dataset[name]
        # Index first. ``load`` then reads only the selected chunks.
        selected = variable.isel(latitude=lat_index, longitude=lon_index, lead_time=lead_index).sel(init_time=init)
        loaded = selected.load()
        _require_budget(started, request.remaining_budget_bytes)
        if "init_time" in getattr(loaded, "dims", ()) and loaded.sizes["init_time"] == 1:
            loaded = loaded.squeeze("init_time")
        if hasattr(loaded, "transpose"):
            loaded = loaded.transpose("lead_time", "latitude", "longitude")
        native[name] = np.asarray(loaded.values, dtype=np.float64)
    return cube_from_native(
        init_time_utc=request.init_time_utc,
        lead_hours=request.lead_hours,
        latitude=latitude[lat_index],
        longitude=longitude[lon_index],
        native=native,
    )


def _require_budget(payload_at_start: int, remaining_budget_bytes: int) -> None:
    spent = _COUNTER["bytes"] - payload_at_start
    if spent > remaining_budget_bytes:
        raise TransferBudgetError(
            f"variable reads transferred {spent} bytes and the remaining budget is {remaining_budget_bytes}"
        )


def interface_receive_bytes() -> int | None:
    """Bytes received on non-loopback interfaces, when the host exposes them.

    This is network traffic. It is not the Icechunk payload and it is not a
    publication time. Windows hosts without this counter return None.
    """

    path = Path("/proc/net/dev")
    if not path.exists():
        return None
    total = 0
    for line in path.read_text(encoding="utf-8").splitlines()[2:]:
        name, rest = line.split(":", 1)
        if name.strip() == "lo":
            continue
        total += int(rest.split()[0])
    return total


def _info_field(info: object, name: str) -> object:
    if isinstance(info, dict):
        return info.get(name)
    return getattr(info, name, None)


def regional_slice_indices(latitude: np.ndarray, longitude: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Positions of the DK1 box inside a global 0.25° axis.

    The caller must slice with these positions before reading chunk bytes.
    """

    lat_index = np.where((latitude <= 58.0 + 1e-6) & (latitude >= 54.5 - 1e-6))[0]
    lon_index = np.where((longitude >= 7.5 - 1e-6) & (longitude <= 11.75 + 1e-6))[0]
    return lat_index, lon_index


def _lead_index(dataset, lead_hours: tuple[int, ...]):
    import numpy as np

    coordinate = dataset["lead_time"]
    # The archive stores lead time as a timedelta. Compare on whole hours.
    hours = np.asarray(coordinate.values).astype("timedelta64[h]").astype(np.int64)
    wanted = np.asarray(lead_hours, dtype=np.int64)
    positions = []
    for hour in wanted:
        matches = np.where(hours == hour)[0]
        if matches.size != 1:
            raise RunUnavailableError(f"lead {int(hour)} is not in the archive", init_time_utc="")
        positions.append(int(matches[0]))
    return np.asarray(positions, dtype=np.int64)


_COUNTER = {"bytes": 0, "get": 0, "partial": 0}
_INSTALLED = False


def _install_counter() -> int:
    global _INSTALLED
    if not _INSTALLED:
        from icechunk.store import IcechunkStore

        original_get = IcechunkStore.get
        original_partial = IcechunkStore.get_partial_values

        async def counting_get(self, key, prototype, byte_range=None):  # noqa: ANN001
            buffer = await original_get(self, key, prototype, byte_range)
            nbytes = _buffer_bytes(buffer)
            _COUNTER["bytes"] += nbytes
            _COUNTER["get"] += nbytes
            return buffer

        async def counting_partial(self, prototype, key_ranges):  # noqa: ANN001
            buffers = await original_partial(self, prototype, key_ranges)
            nbytes = sum(_buffer_bytes(buffer) for buffer in buffers)
            _COUNTER["bytes"] += nbytes
            _COUNTER["partial"] += nbytes
            return buffers

        IcechunkStore.get = counting_get  # type: ignore[method-assign]
        IcechunkStore.get_partial_values = counting_partial  # type: ignore[method-assign]
        _INSTALLED = True
    return _COUNTER["bytes"]


def _counter_delta(before: int) -> int:
    return _COUNTER["bytes"] - before


def _buffer_bytes(buffer) -> int:  # noqa: ANN001
    """Bytes in one store buffer.

    Zarr's ``Buffer`` reports its size through ``len``, not ``nbytes``.
    ``bytes(buffer)`` is not used: it does not return the payload.
    """

    if buffer is None:
        return 0
    try:
        return len(buffer)
    except TypeError:
        return 0


def _is_missing(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "not found" in text or "no such" in text or "missing" in text and "init" in text
