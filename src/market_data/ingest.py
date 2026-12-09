"""Resumable neighbour-price ingestion.

A batch is skipped only when it is complete: every expected UTC interval
for all five requested zones has a finite EUR price. Partial and empty
responses stay retryable. Each attempt is a new immutable snapshot.
A later incomplete attempt does not delete a finite price already stored.
HTTP 429 waits for the full Retry-After and is never stored as an empty series.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol, TextIO

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient, PageBatch
from dk1_power.data.errors import IncompleteRequestError, PaginationError, SchemaError
from dk1_power.data.timestamps import (
    COPENHAGEN,
    danish_calendar_window,
    expected_utc_interval_starts,
    in_half_open,
    local_window_to_utc,
)
from market_data.aggregate import build_neighbour_hours
from market_data.plan import NEIGHBOUR_ZONES, PAGE_LIMIT, PriceBatch
from market_data.records import NativePrice, parse_records
from market_data.store import RECOVERY_PROCEDURE, NeighbourStore, Snapshot, SnapshotIntegrityError

logger = logging.getLogger(__name__)

Sleeper = Callable[[float], None]
Clock = Callable[[], datetime]
OUTER_ATTEMPTS = 6
_RETRY_AFTER = re.compile(r"Retry-After ([0-9]+(?:\.[0-9]+)?)")


class BatchFailure(Exception):
    """The attempt failed. Complete batches stay complete. Finite prices stay."""

    def __init__(self, batch: PriceBatch, message: str) -> None:
        super().__init__(message)
        self.batch = batch
        self.message = message


class SupportsFetch(Protocol):
    def __call__(self, batch: PriceBatch) -> tuple[list[dict[str, object]], list[dict[str, int]]]: ...


@dataclass(frozen=True)
class BatchResult:
    logical_id: str
    dataset: str
    local_start: date
    local_end: date
    observed: int
    expected: int
    missing: int
    nulls: int
    status: str
    error: str = ""


def batch_id_for(batch: PriceBatch) -> str:
    payload = {
        "dataset": batch.dataset,
        "local_end_exclusive": batch.local_end.isoformat(),
        "local_start": batch.local_start.isoformat(),
        "zones": list(batch.zones),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def neighbour_settings() -> Settings:
    """Page size used by the historical DK1 checks, with a longer read timeout.

    ``max_retry_seconds`` stays at the project budget. A longer Retry-After
    is honoured by :func:`fetch_pages` instead of inside the shared client,
    so the DK1 client defaults are unchanged.
    """

    return Settings(
        page_limit=PAGE_LIMIT,
        max_pages=5,
        min_interval_seconds=3.0,
        read_timeout_seconds=180.0,
        max_attempts=4,
        max_retry_seconds=90.0,
    )


def fetch_pages(
    client: EnerginetClient,
    batch: PriceBatch,
    *,
    sleeper: Sleeper = time.sleep,
    attempts: int = OUTER_ATTEMPTS,
) -> PageBatch:
    """Paginate one batch. A long Retry-After is waited out in full."""

    last: PaginationError | None = None
    for attempt in range(1, attempts + 1):
        api_start, api_end = danish_calendar_window(batch.local_start, batch.local_end)
        try:
            return client.paginate(
                batch.dataset,
                params={
                    "start": api_start,
                    "end": api_end,
                    "filter": batch.filter_json(),
                    "sort": batch.spec_sort,
                },
                key_fields=batch.key_fields,
                limit=client.settings.page_limit,
                max_pages=client.settings.max_pages,
            )
        except PaginationError as exc:
            last = exc
            wait = _retry_after_seconds(exc)
            if wait is None or attempt == attempts:
                raise
            logger.warning(
                "neighbour_rate_limit",
                extra={"market_data_event": {"attempt": attempt, "retry_after_seconds": wait}},
            )
            sleeper(wait)
    if last is None:
        raise BatchFailure(batch, "pagination produced no result")
    raise last


def run_batch(
    batch: PriceBatch,
    store: NeighbourStore,
    fetch: SupportsFetch,
    *,
    clock: Clock | None = None,
) -> BatchResult:
    """Download when the logical batch is not complete. Return its status."""

    now = clock or (lambda: datetime.now(UTC))
    logical_id = batch_id_for(batch)
    if store.is_complete(logical_id):
        observed, expected, missing, nulls = store.run_counts(logical_id)
        return _result(batch, logical_id, observed, expected, missing, nulls, "complete")
    try:
        snapshot, records, corrupt = _snapshot_for_attempt(batch, store, logical_id, fetch, now)
        native = _require_inside_window(batch, parse_records(batch, records))
    except BatchFailure as exc:
        store.mark_attempt(batch, logical_id, status="failed", error=exc.message, updated_at=now())
        raise
    window_start, window_end = local_window_to_utc(batch.local_start, batch.local_end)
    incoming = [_native_row(row, snapshot) for row in native]
    merged = store.merge_native(batch, incoming, window_start=window_start, window_end=window_end)
    merged_native = [_native_from_row(row) for row in merged]
    coverage, gaps = cover_native(batch, merged_native, logical_id)
    hourly = build_neighbour_hours(
        merged_native,
        dataset=batch.dataset,
        local_start=batch.local_start,
        local_end=batch.local_end,
        zones=batch.zones,
        built_at=snapshot.retrieved_at,
    )
    observed, expected, missing, nulls = _totals(coverage)
    status = "complete" if _is_complete(batch, coverage) else "partial"
    note = _attempt_note(records, status, corrupt)
    store.replace_derived(
        batch,
        logical_id,
        snapshot,
        status=status,
        coverage_rows=coverage,
        gap_rows=gaps,
        hourly_rows=hourly,
        observed=observed,
        expected=expected,
        missing=missing,
        nulls=nulls,
        error=note,
        window_start=window_start,
        window_end=window_end,
    )
    return _result(batch, logical_id, observed, expected, missing, nulls, status, note)


def run_batches(
    batches: list[PriceBatch],
    store: NeighbourStore,
    fetch: SupportsFetch,
    *,
    stop_on_failure: bool = True,
    clock: Clock | None = None,
    progress: TextIO | None = None,
) -> list[BatchResult]:
    """Run batches in order. A transport failure stops the sequence."""

    stream = progress if progress is not None else sys.stdout
    outcomes: list[BatchResult] = []
    total = len(batches)
    for index, batch in enumerate(batches, start=1):
        try:
            result = run_batch(batch, store, fetch, clock=clock)
        except BatchFailure as exc:
            observed, expected, missing, nulls = store.run_counts(batch_id_for(batch))
            result = _result(batch, batch_id_for(batch), observed, expected, missing, nulls, "failed", exc.message)
            _emit_progress(stream, index, total, result)
            outcomes.append(result)
            if stop_on_failure:
                break
            continue
        _emit_progress(stream, index, total, result)
        outcomes.append(result)
    return outcomes


def cover_native(
    batch: PriceBatch,
    native: list[NativePrice],
    logical_id: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    by_zone_day: dict[tuple[date, str], list[NativePrice]] = {}
    for row in native:
        by_zone_day.setdefault((row.delivery_time_utc.astimezone(COPENHAGEN).date(), row.price_area), []).append(row)
    coverage: list[dict[str, object]] = []
    gaps: list[dict[str, object]] = []
    day = batch.local_start
    while day < batch.local_end:
        expected = expected_utc_interval_starts(day, batch.step)
        for zone in batch.zones:
            observed = by_zone_day.get((day, zone), [])
            observed_instants = {row.delivery_time_utc for row in observed}
            missing = [instant for instant in expected if instant not in observed_instants]
            coverage.append(
                {
                    "local_day": day,
                    "price_area": zone,
                    "source_dataset": batch.dataset,
                    "resolution": batch.resolution,
                    "expected_count": len(expected),
                    "observed_count": len(observed_instants),
                    "null_price_count": sum(1 for row in observed if row.price_eur is None),
                    "missing_count": len(missing),
                    "batch_id": logical_id,
                }
            )
            for instant in missing:
                gaps.append(
                    {
                        "delivery_time_utc": instant,
                        "local_day": day,
                        "price_area": zone,
                        "source_dataset": batch.dataset,
                    }
                )
        day += timedelta(days=1)
    return coverage, gaps


def _snapshot_for_attempt(
    batch: PriceBatch,
    store: NeighbourStore,
    logical_id: str,
    fetch: SupportsFetch,
    clock: Clock,
) -> tuple[Snapshot, list[dict[str, object]], list[object]]:
    pending, corrupt = store.pending_snapshot(logical_id)
    if pending is not None:
        return pending, store.read_verified(pending), corrupt
    request_started_at = clock()
    try:
        records, pages = fetch(batch)
    except (PaginationError, SchemaError, OSError, SnapshotIntegrityError) as exc:
        raise BatchFailure(batch, _with_corrupt(str(exc), corrupt)) from exc
    try:
        _require_inside_window(batch, parse_records(batch, records))
    except SchemaError as exc:
        raise BatchFailure(batch, _with_corrupt(str(exc), corrupt)) from exc
    retrieved_at = clock()
    api_start, api_end = danish_calendar_window(batch.local_start, batch.local_end)
    snapshot = store.write_snapshot(
        batch,
        logical_id,
        records,
        pages,
        request_started_at=request_started_at,
        retrieved_at=retrieved_at,
        request={
            "start": api_start,
            "end": api_end,
            "filter": batch.filter_json(),
            "sort": batch.spec_sort,
            "limit": str(PAGE_LIMIT),
        },
    )
    return snapshot, records, corrupt


def _is_complete(batch: PriceBatch, coverage: list[dict[str, object]]) -> bool:
    """True only when every requested zone is one of the five and every price is present."""

    if set(batch.zones) != set(NEIGHBOUR_ZONES) or len(batch.zones) != len(NEIGHBOUR_ZONES):
        return False
    if {str(row["price_area"]) for row in coverage} != set(NEIGHBOUR_ZONES):
        return False
    if not coverage:
        return False
    return all(
        int(row["missing_count"]) == 0
        and int(row["null_price_count"]) == 0
        and int(row["observed_count"]) == int(row["expected_count"])
        and int(row["expected_count"]) > 0
        for row in coverage
    )


def _totals(coverage: list[dict[str, object]]) -> tuple[int, int, int, int]:
    observed = sum(int(row["observed_count"]) for row in coverage)
    expected = sum(int(row["expected_count"]) for row in coverage)
    missing = sum(int(row["missing_count"]) for row in coverage)
    nulls = sum(int(row["null_price_count"]) for row in coverage)
    return observed, expected, missing, nulls


def _emit_progress(stream: TextIO, index: int, total: int, result: BatchResult) -> None:
    print(
        f"batch {index}/{total} {result.dataset} {result.local_start.isoformat()} {result.local_end.isoformat()} "
        f"observed={result.observed} expected={result.expected} missing={result.missing} "
        f"nulls={result.nulls} status={result.status}",
        file=stream,
        flush=True,
    )


def _result(
    batch: PriceBatch,
    logical_id: str,
    observed: int,
    expected: int,
    missing: int,
    nulls: int,
    status: str,
    error: str = "",
) -> BatchResult:
    return BatchResult(
        logical_id,
        batch.dataset,
        batch.local_start,
        batch.local_end,
        observed,
        expected,
        missing,
        nulls,
        status,
        error,
    )


def _native_row(row: NativePrice, snapshot: Snapshot) -> dict[str, object]:
    return {
        "delivery_time_utc": row.delivery_time_utc,
        "local_wall": row.local_wall,
        "price_area": row.price_area,
        "price_eur": row.price_eur,
        "price_dkk": row.price_dkk,
        "source_dataset": row.source_dataset,
        "resolution": row.resolution,
        "batch_id": snapshot.snapshot_id,
        "retrieved_at": snapshot.retrieved_at,
    }


def _native_from_row(row: dict[str, object]) -> NativePrice:
    delivery = row["delivery_time_utc"]
    if not isinstance(delivery, datetime):
        raise SchemaError("merged native row has no UTC timestamp")
    price = row["price_eur"]
    dkk = row["price_dkk"]
    return NativePrice(
        delivery,
        str(row["local_wall"]),
        str(row["price_area"]),
        None if price is None else float(price),
        None if dkk is None else float(dkk),
        str(row["source_dataset"]),
        str(row["resolution"]),
    )


def _require_inside_window(batch: PriceBatch, native: list[NativePrice]) -> list[NativePrice]:
    start, end = local_window_to_utc(batch.local_start, batch.local_end)
    outside = [row for row in native if not in_half_open(row.delivery_time_utc, start, end)]
    if outside:
        first = outside[0]
        raise SchemaError(
            f"{batch.dataset} returned {len(outside)} rows outside {batch.local_start.isoformat()} "
            f"to {batch.local_end.isoformat()}, starting at {first.delivery_time_utc.isoformat()}"
        )
    return native


def _attempt_note(records: list[object], status: str, corrupt: list[object]) -> str:
    parts: list[str] = []
    if status == "partial" and not records:
        parts.append("empty historical response; the batch is not complete")
    if corrupt:
        names = ", ".join(str(path) for path in corrupt)
        parts.append(f"Unreadable snapshot left in place: {names}. {RECOVERY_PROCEDURE}")
    return " ".join(parts)


def _with_corrupt(message: str, corrupt: list[object]) -> str:
    if not corrupt:
        return message
    names = ", ".join(str(path) for path in corrupt)
    return f"{message} Unreadable snapshot left in place: {names}. {RECOVERY_PROCEDURE}"


def _retry_after_seconds(exc: PaginationError) -> float | None:
    cause = exc.cause
    if not isinstance(cause, IncompleteRequestError) or cause.status_code != 429:
        return None
    match = _RETRY_AFTER.search(str(cause))
    if match is None:
        return None
    return float(match.group(1))
