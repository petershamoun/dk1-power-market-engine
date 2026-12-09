"""Resumable ingestion. A published snapshot is not downloaded again."""

from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from dk1_power.forecasting.origin import as_utc, as_utc_exact
from dk1_power.weather_data.availability import availability_probe
from dk1_power.weather_data.errors import (
    PartialFileError,
    RetryableReadError,
    RunUnavailableError,
    TransferBudgetError,
    WeatherError,
)
from dk1_power.weather_data.plan import PlannedRun
from dk1_power.weather_data.reader import ArchiveIdentity, ForecastReader, ReadRequest
from dk1_power.weather_data.store import (
    StoredRun,
    WeatherLayout,
    find_run,
    verify_snapshot,
    write_manifest,
    write_snapshot,
)


@dataclass(frozen=True)
class IngestConfig:
    budget_bytes: int
    attempts: int = 4
    backoff_seconds: float = 0.01
    backoff_cap_seconds: float = 30.0
    refresh: bool = False


@dataclass
class IngestReport:
    batch_id: str
    batch_started_at_utc: str
    payload_bytes: int
    network_bytes: int | None
    bytes_transferred: int
    completed: list[str]
    skipped: list[str]
    missing: list[str]
    failed: list[str]
    stopped_for_budget: bool
    manifest_path: str


def ingest(
    runs: tuple[PlannedRun, ...],
    reader: ForecastReader,
    layout: WeatherLayout,
    config: IngestConfig,
    *,
    sleep=time.sleep,  # noqa: ANN001
    clock: Callable[[], datetime] | None = None,
    progress: Callable[[str], None] | None = None,
) -> IngestReport:
    """Download planned runs until the window is done or the budget stops it.

    ``sleep`` and ``clock`` are injectable. Progress is one flushed line per
    run. ``batch_started_at_utc`` is when this process started the batch.
    ``retrieved_at_utc`` on a stored run is when that run finished downloading.
    Neither clock is a historical publication time.
    """

    layout.ensure()
    report_progress = _stderr_progress if progress is None else progress
    batch_started = _tick(clock)
    started = time.perf_counter()
    batch_id = batch_started.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    completed: list[str] = []
    skipped: list[str] = []
    missing: list[str] = []
    failed: list[str] = []
    actions: list[dict[str, str]] = []
    stopped = False
    bytes_at_start = reader.bytes_read
    total = len(runs)
    for index, planned in enumerate(runs, start=1):
        delivery = planned.delivery_local_date.isoformat()
        if planned.status != "planned" or planned.init_time_utc is None:
            missing.append(delivery)
            actions.append({"delivery": delivery, "action": planned.status})
            _emit(report_progress, index, total, delivery, planned.status, reader, config, bytes_at_start, started, 0)
            continue
        init = as_utc(planned.init_time_utc)
        existing = None if config.refresh else find_run(layout, init)
        if existing is not None:
            verify_snapshot(layout, existing)
            skipped.append(init.isoformat())
            actions.append({"delivery": delivery, "action": "skipped", "init": init.isoformat()})
            _emit(
                report_progress,
                index,
                total,
                delivery,
                "skipped",
                reader,
                config,
                bytes_at_start,
                started,
                existing.nbytes,
            )
            continue
        try:
            cube = _read_with_retry(reader, planned, config, sleep, bytes_at_start)
        except TransferBudgetError as exc:
            stopped = True
            actions.append({"delivery": delivery, "action": "budget_exceeded", "detail": str(exc)})
            _emit(
                report_progress,
                index,
                total,
                delivery,
                "stopped_for_budget",
                reader,
                config,
                bytes_at_start,
                started,
                0,
            )
            break
        except RunUnavailableError:
            missing.append(delivery)
            actions.append({"delivery": delivery, "action": "unavailable", "init": init.isoformat()})
            _emit(report_progress, index, total, delivery, "unavailable", reader, config, bytes_at_start, started, 0)
            continue
        except WeatherError as exc:
            failed.append(init.isoformat())
            actions.append({"delivery": delivery, "action": "failed", "detail": str(exc)})
            _emit(report_progress, index, total, delivery, "failed", reader, config, bytes_at_start, started, 0)
            continue
        completed_at = _tick(clock)
        record = _record(planned, reader.identity, batch_started, completed_at)
        try:
            stored = write_snapshot(layout, cube, record)
        except PartialFileError as exc:
            failed.append(init.isoformat())
            actions.append({"delivery": delivery, "action": "partial_discarded", "detail": str(exc)})
            _emit(
                report_progress, index, total, delivery, "partial_discarded", reader, config, bytes_at_start, started, 0
            )
            continue
        completed.append(stored.init_time_utc)
        actions.append(
            {
                "delivery": delivery,
                "action": "stored",
                "init": stored.init_time_utc,
                "sha256": stored.sha256,
                "evidence": stored.availability_evidence,
                "snapshot": stored.archive_snapshot_id,
                "batch_started_at_utc": stored.batch_started_at_utc,
                "retrieved_at_utc": stored.retrieved_at_utc,
                "published_at_utc": stored.published_at_utc,
            }
        )
        _emit(report_progress, index, total, delivery, "stored", reader, config, bytes_at_start, started, stored.nbytes)
    payload_bytes = _spent(reader, bytes_at_start)
    network_bytes = _network(reader)
    manifest_payload = {
        "batch_id": batch_id,
        "batch_started_at_utc": _iso(batch_started),
        "payload_bytes": payload_bytes,
        "network_bytes": network_bytes,
        "bytes_transferred": payload_bytes,
        "archive_snapshot_id": reader.identity.snapshot_id,
        "archive_version": reader.identity.dataset_version,
        "archive_written_at_utc": _iso(reader.identity.archive_written_at_utc),
        "note": "batch_started_at_utc and retrieved_at_utc are retrieval clocks, not publication times",
        "actions": actions,
    }
    manifest = write_manifest(layout, batch_id, manifest_payload)
    return IngestReport(
        batch_id=batch_id,
        batch_started_at_utc=_iso(batch_started),
        payload_bytes=payload_bytes,
        network_bytes=network_bytes,
        bytes_transferred=payload_bytes,
        completed=completed,
        skipped=skipped,
        missing=missing,
        failed=failed,
        stopped_for_budget=stopped,
        manifest_path=str(manifest),
    )


def format_progress(
    *,
    index: int,
    total: int,
    delivery: str,
    status: str,
    payload_bytes: int,
    network_bytes: int | None,
    budget_remaining_bytes: int,
    elapsed_seconds: float,
    stored_bytes: int,
) -> str:
    """One progress line. Icechunk payload and network traffic stay separate."""

    network = "na" if network_bytes is None else f"{network_bytes / 1_000_000:.3f}"
    return (
        f"run {index}/{total} delivery={delivery} status={status} "
        f"payload_mb={payload_bytes / 1_000_000:.3f} network_mb={network} "
        f"budget_remaining_mb={budget_remaining_bytes / 1_000_000:.3f} "
        f"elapsed_s={elapsed_seconds:.1f} stored_bytes={stored_bytes}"
    )


def _tick(clock: Callable[[], datetime] | None) -> datetime:
    if clock is None:
        return datetime.now(UTC)
    return clock()


def _emit(
    progress: Callable[[str], None],
    index: int,
    total: int,
    delivery: str,
    status: str,
    reader: ForecastReader,
    config: IngestConfig,
    bytes_at_start: int,
    started: float,
    stored_bytes: int,
) -> None:
    progress(
        format_progress(
            index=index,
            total=total,
            delivery=delivery,
            status=status,
            payload_bytes=_spent(reader, bytes_at_start),
            network_bytes=_network(reader),
            budget_remaining_bytes=_remaining(config, reader, bytes_at_start),
            elapsed_seconds=time.perf_counter() - started,
            stored_bytes=stored_bytes,
        )
    )


def _stderr_progress(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _spent(reader: ForecastReader, bytes_at_start: int) -> int:
    return reader.bytes_read - bytes_at_start


def _remaining(config: IngestConfig, reader: ForecastReader, bytes_at_start: int) -> int:
    return config.budget_bytes - _spent(reader, bytes_at_start)


def _network(reader: ForecastReader) -> int | None:
    value = getattr(reader, "network_bytes", None)
    if value is None:
        return None
    return int(value)


def _read_with_retry(
    reader: ForecastReader,
    planned: PlannedRun,
    config: IngestConfig,
    sleep,  # noqa: ANN001
    bytes_at_start: int,
) -> object:
    init = as_utc(planned.init_time_utc)
    last: Exception | None = None
    for attempt in range(config.attempts):
        remaining = _remaining(config, reader, bytes_at_start)
        if remaining <= 0:
            raise TransferBudgetError("budget exhausted by earlier attempts")
        request = ReadRequest(
            init_time_utc=init,
            lead_hours=planned.lead_hours,
            remaining_budget_bytes=remaining,
        )
        try:
            return reader.read(request)
        except TransferBudgetError:
            raise
        except RunUnavailableError:
            raise
        except RetryableReadError as exc:
            last = exc
            if attempt == config.attempts - 1:
                break
            delay = min(config.backoff_cap_seconds, config.backoff_seconds * (2**attempt))
            sleep(delay)
    raise RetryableReadError(str(last) if last else "read failed")


def _record(
    planned: PlannedRun,
    identity: ArchiveIdentity,
    batch_started: datetime,
    retrieved: datetime,
) -> StoredRun:
    init = as_utc(planned.init_time_utc)
    probe = availability_probe(
        init_time_utc=init,
        origin_at_utc=as_utc(planned.origin_at_utc),
        retrieved_at_utc=retrieved,
        vintage_id=f"gfs-{init.strftime('%Y%m%dT%H%MZ')}-{identity.snapshot_id}",
    )
    if probe.published_at_utc is not None:
        raise WeatherError("reconstructed GFS availability must not carry a publication timestamp")
    if probe.availability_evidence != planned.availability_evidence:
        raise WeatherError("plan evidence does not match the availability probe")
    return StoredRun(
        delivery_local_date=planned.delivery_local_date.isoformat(),
        init_time_utc=init.isoformat(),
        role=planned.role,
        origin_at_utc=as_utc(planned.origin_at_utc).isoformat(),
        earliest_eligible_at_utc=as_utc(planned.earliest_eligible_at_utc).isoformat(),
        availability_track=probe.availability_track,
        availability_evidence=probe.availability_evidence,
        published_at_utc="",
        batch_started_at_utc=_iso(batch_started),
        retrieved_at_utc=_iso(retrieved),
        archive_snapshot_id=identity.snapshot_id,
        archive_written_at_utc=_iso(identity.archive_written_at_utc),
        archive_version=identity.dataset_version,
        dataset_id=identity.dataset_id,
        lead_start=planned.lead_hours[0],
        lead_end=planned.lead_hours[-1],
        source_incomplete=planned.source_incomplete,
        status="complete",
        sha256="",
        nbytes=0,
        path="",
        n_negative_hourly_shortwave=0,
        n_nan_lead0_shortwave=0,
    )


def _iso(instant: datetime | None) -> str:
    if instant is None:
        return ""
    return as_utc_exact(instant).isoformat()


def default_output(path: str | None) -> Path:
    if path:
        return Path(path)
    return Path("data") / "weather"
