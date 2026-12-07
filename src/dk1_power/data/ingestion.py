"""Historical, incremental, and revision ingestion.

Requests use complete Danish local calendar days, then keep records whose
UTC key falls in the matching half-open interval. Elspotprices is not
downloaded again once the requested window has a successful promoted run,
unless ``force`` is set. Settlement revisions use a separate, longer window
from the routine incremental lookback.

A failed or incomplete retrieval is stored as an incomplete raw snapshot
when any records were received, and it is not promoted.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient, PageTrace
from dk1_power.data.errors import (
    EnerginetError,
    PaginationError,
    SchemaError,
)
from dk1_power.data.metadata import check_metadata, check_records
from dk1_power.data.schemas import DatasetSpec
from dk1_power.data.storage import Provenance, Warehouse
from dk1_power.data.timestamps import (
    TimestampParseError,
    danish_calendar_window,
    in_half_open,
    local_window_to_utc,
    parse_source_utc,
    subtract_months,
)

logger = logging.getLogger(__name__)


class IngestionSummary(BaseModel):
    dataset: str
    status: str
    mode: str
    local_start: date | None = None
    local_end_exclusive: date | None = None
    record_count: int = 0
    page_count: int = 0
    batch_id: str | None = None
    promoted: bool = False
    message: str = ""
    exit_code: int = 0


def plan_window(
    spec: DatasetSpec,
    *,
    mode: str,
    today: date,
    start: date | None = None,
    end: date | None = None,
    refresh_days: int | None = None,
    revision_months: int | None = None,
    settings: Settings,
) -> tuple[date, date] | IngestionSummary:
    """Resolve a Danish-local half-open window, or a no-download summary."""

    if spec.discontinued and mode != "historical":
        return IngestionSummary(
            dataset=spec.name,
            status="skipped",
            mode=mode,
            message=(
                "Elspotprices is discontinued. It is not polled incrementally or on a "
                "refresh schedule. Pass an explicit Danish-local --start and --end. "
                "A window that already has a successful ingestion is skipped unless --force is set."
            ),
            exit_code=0,
        )
    if mode == "historical":
        if start is None or end is None:
            raise ValueError("historical ingestion requires start and end")
        return start, end
    if mode == "incremental":
        lookback = {
            "ProductionConsumptionSettlement": settings.settlement_incremental_days,
            "DayAheadPrices": settings.price_incremental_days,
            "Forecasts_Hour": settings.forecast_incremental_days,
        }[spec.name]
        return today - timedelta(days=lookback), _routine_end(spec.name, today)
    if mode == "refresh":
        if refresh_days is None or refresh_days <= 0:
            raise ValueError("refresh_days must be positive")
        return today - timedelta(days=refresh_days), _routine_end(spec.name, today)
    if mode == "revision":
        if spec.name != "ProductionConsumptionSettlement":
            raise ValueError("revision refresh is defined for settlement only")
        months = settings.revision_months if revision_months is None else revision_months
        if months <= 0:
            raise ValueError("revision_months must be positive")
        return subtract_months(today, months), today
    raise ValueError(f"unknown ingestion mode {mode}")


def ingest_dataset(
    *,
    settings: Settings,
    warehouse: Warehouse,
    client: EnerginetClient,
    spec: DatasetSpec,
    mode: str,
    start: date,
    end: date,
    force: bool = False,
    run_id: str | None = None,
    batch_id: str | None = None,
) -> IngestionSummary:
    if start >= end:
        raise ValueError("local end date must be after local start date")
    started = datetime.now(UTC)
    run = run_id or str(uuid.uuid4())
    batch = batch_id or str(uuid.uuid4())
    if spec.discontinued and not force and _window_covered(warehouse, spec.name, start, end):
        summary = IngestionSummary(
            dataset=spec.name,
            status="skipped",
            mode=mode,
            local_start=start,
            local_end_exclusive=end,
            message=(
                "Elspotprices coverage for this Danish-local window is already validated. "
                "The discontinued dataset was not downloaded again."
            ),
            exit_code=0,
        )
        _record(warehouse, summary, run, started, batch)
        return summary

    try:
        metadata_payload = client.get_metadata(spec.name)
        checked = check_metadata(spec, metadata_payload)
    except (EnerginetError, SchemaError) as exc:
        return _finish_failure(
            warehouse,
            spec=spec,
            mode=mode,
            start=start,
            end=end,
            run_id=run,
            batch_id=batch,
            started=started,
            exc=exc,
            records=[],
            pages=[],
            metadata_hash="",
            metadata_last_update=None,
            extra_columns=[],
            request={},
        )

    request_base = {
        "price_area": settings.price_area,
        "filter": f'{{"PriceArea":["{settings.price_area}"]}}',
        "sort": spec.sort,
        "chunk_days": settings.chunk_days,
    }
    collected: list[dict[str, Any]] = []
    pages: list[dict[str, int]] = []
    try:
        for chunk_start, chunk_end in _chunks(start, end, settings.chunk_days):
            api_start, api_end = danish_calendar_window(chunk_start, chunk_end)
            batch_result = client.paginate(
                spec.name,
                params={
                    "start": api_start,
                    "end": api_end,
                    "filter": request_base["filter"],
                    "sort": spec.sort,
                },
                key_fields=spec.key_fields,
                limit=settings.page_limit,
                max_pages=settings.max_pages,
            )
            collected.extend(batch_result.records)
            pages.extend(_page_dicts(batch_result.pages))
    except PaginationError as exc:
        collected.extend(exc.records)
        pages.extend(exc.pages)
        return _finish_failure(
            warehouse,
            spec=spec,
            mode=mode,
            start=start,
            end=end,
            run_id=run,
            batch_id=batch,
            started=started,
            exc=exc,
            records=collected,
            pages=pages,
            metadata_hash=checked.metadata_hash,
            metadata_last_update=checked.last_metadata_update,
            extra_columns=list(checked.extra_columns),
            request=request_base,
            incomplete=True,
        )
    except EnerginetError as exc:
        return _finish_failure(
            warehouse,
            spec=spec,
            mode=mode,
            start=start,
            end=end,
            run_id=run,
            batch_id=batch,
            started=started,
            exc=exc,
            records=collected,
            pages=pages,
            metadata_hash=checked.metadata_hash,
            metadata_last_update=checked.last_metadata_update,
            extra_columns=list(checked.extra_columns),
            request=request_base,
            incomplete=True,
        )

    try:
        unexpected = check_records(spec, collected, extra_columns=checked.extra_columns)
        kept, excluded = _split_window(spec, collected, start, end)
        _reject_duplicate_keys(spec, kept)
    except (SchemaError, TimestampParseError) as exc:
        return _finish_failure(
            warehouse,
            spec=spec,
            mode=mode,
            start=start,
            end=end,
            run_id=run,
            batch_id=batch,
            started=started,
            exc=exc,
            records=collected,
            pages=pages,
            metadata_hash=checked.metadata_hash,
            metadata_last_update=checked.last_metadata_update,
            extra_columns=list(checked.extra_columns),
            request=request_base,
        )

    extra_columns = list(checked.extra_columns) + [name for name in unexpected if name not in checked.extra_columns]
    retrieved_at = datetime.now(UTC)
    message = f"Promoted {len(kept)} {spec.name} rows for Danish-local [{start.isoformat()}, {end.isoformat()})."
    if excluded:
        message += f" Excluded {len(excluded)} rows outside the UTC window."
    if extra_columns:
        message += f" Extra columns kept in the raw snapshot: {', '.join(extra_columns)}."
    if not kept and spec.discontinued:
        message += " No rows were returned, so coverage was not marked as validated."
    warehouse.write_raw_snapshot(
        spec,
        batch_id=batch,
        retrieved_at=retrieved_at,
        records=kept,
        excluded=excluded,
        status="complete",
        metadata_hash=checked.metadata_hash,
        metadata_last_update=checked.last_metadata_update,
        extra_columns=extra_columns,
        local_start=start,
        local_end_exclusive=end,
        request=request_base,
        pages=pages,
        message=message,
    )
    promoted = False
    try:
        if kept:
            warehouse.promote(
                spec,
                kept,
                Provenance(
                    batch_id=batch,
                    retrieved_at=retrieved_at,
                    metadata_hash=checked.metadata_hash,
                    metadata_last_update=checked.last_metadata_update,
                ),
            )
            promoted = True
    except Exception as exc:
        warehouse.write_raw_snapshot(
            spec,
            batch_id=batch,
            retrieved_at=retrieved_at,
            records=kept,
            excluded=excluded,
            status="incomplete",
            metadata_hash=checked.metadata_hash,
            metadata_last_update=checked.last_metadata_update,
            extra_columns=extra_columns,
            local_start=start,
            local_end_exclusive=end,
            request=request_base,
            pages=pages,
            message=f"Promotion failed: {exc}",
        )
        summary = IngestionSummary(
            dataset=spec.name,
            status="failed",
            mode=mode,
            local_start=start,
            local_end_exclusive=end,
            record_count=len(kept),
            page_count=len(pages),
            batch_id=batch,
            promoted=False,
            message=f"Promotion failed and the batch was not committed: {exc}",
            exit_code=1,
        )
        _record(warehouse, summary, run, started, batch)
        return summary

    summary = IngestionSummary(
        dataset=spec.name,
        status="success",
        mode=mode,
        local_start=start,
        local_end_exclusive=end,
        record_count=len(kept),
        page_count=len(pages),
        batch_id=batch,
        promoted=promoted,
        message=message,
        exit_code=0,
    )
    _record(warehouse, summary, run, started, batch)
    logger.info("ingestion_complete", extra={"dk1_event": summary.model_dump(mode="json")})
    return summary


def _routine_end(dataset: str, today: date) -> date:
    """Exclusive Danish-local end for a routine update.

    Settlement stops at the current local date because the series is
    published with a delay. Day-ahead prices and hourly forecasts include
    the next delivery day, so their exclusive end is two local dates ahead.
    """

    if dataset == "ProductionConsumptionSettlement":
        return today
    return today + timedelta(days=2)


def _chunks(start: date, end: date, chunk_days: int) -> list[tuple[date, date]]:
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor < end:
        nxt = min(end, cursor + timedelta(days=chunk_days))
        chunks.append((cursor, nxt))
        cursor = nxt
    return chunks


def _split_window(
    spec: DatasetSpec,
    records: list[dict[str, Any]],
    start: date,
    end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    window_start, window_end = local_window_to_utc(start, end)
    kept: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for record in records:
        instant = parse_source_utc(str(record[spec.utc_field]))
        if in_half_open(instant, window_start, window_end):
            kept.append(record)
        else:
            excluded.append(record)
    return kept, excluded


def _reject_duplicate_keys(spec: DatasetSpec, records: list[dict[str, Any]]) -> None:
    seen: dict[tuple[object, ...], dict[str, Any]] = {}
    for record in records:
        key = tuple(record.get(field) for field in spec.key_fields)
        previous = seen.get(key)
        if previous is None:
            seen[key] = record
            continue
        if previous != record:
            raise SchemaError(f"{spec.name} has conflicting rows for source key {key}")
        raise SchemaError(f"{spec.name} has a duplicate source key {key}")


def _window_covered(warehouse: Warehouse, dataset: str, start: date, end: date) -> bool:
    needed: set[date] = set()
    cursor = start
    while cursor < end:
        needed.add(cursor)
        cursor += timedelta(days=1)
    covered: set[date] = set()
    for window_start, window_end in warehouse.successful_windows(dataset):
        cursor = window_start
        while cursor < window_end:
            covered.add(cursor)
            cursor += timedelta(days=1)
    return needed <= covered


def _finish_failure(
    warehouse: Warehouse,
    *,
    spec: DatasetSpec,
    mode: str,
    start: date,
    end: date,
    run_id: str,
    batch_id: str,
    started: datetime,
    exc: Exception,
    records: list[dict[str, Any]],
    pages: list[dict[str, int]],
    metadata_hash: str,
    metadata_last_update: str | None,
    extra_columns: list[str],
    request: dict[str, Any],
    incomplete: bool = False,
) -> IngestionSummary:
    status, exit_code = _failure_status(exc, incomplete=incomplete)
    message = f"{spec.name} ingestion {status}: {exc}. The retrieval was not reported as a complete success."
    if records:
        try:
            warehouse.write_raw_snapshot(
                spec,
                batch_id=batch_id,
                retrieved_at=datetime.now(UTC),
                records=records,
                excluded=[],
                status="incomplete",
                metadata_hash=metadata_hash or "unavailable",
                metadata_last_update=metadata_last_update,
                extra_columns=extra_columns,
                local_start=start,
                local_end_exclusive=end,
                request=request,
                pages=pages,
                message=message,
            )
        except (TypeError, ValueError, SchemaError) as write_exc:
            message += f" The incomplete raw snapshot could not be written: {write_exc}."
    summary = IngestionSummary(
        dataset=spec.name,
        status=status,
        mode=mode,
        local_start=start,
        local_end_exclusive=end,
        record_count=len(records),
        page_count=len(pages),
        batch_id=batch_id if records else None,
        promoted=False,
        message=message,
        exit_code=exit_code,
    )
    _record(warehouse, summary, run_id, started, batch_id if records else None)
    logger.warning("ingestion_failed", extra={"dk1_event": summary.model_dump(mode="json")})
    return summary


def _record(
    warehouse: Warehouse,
    summary: IngestionSummary,
    run_id: str,
    started: datetime,
    batch_id: str | None,
) -> None:
    warehouse.record_run(
        run_id=run_id,
        dataset=summary.dataset,
        mode=summary.mode,
        status=summary.status,
        local_start=summary.local_start,
        local_end_exclusive=summary.local_end_exclusive,
        started_at=started,
        finished_at=datetime.now(UTC),
        record_count=summary.record_count,
        page_count=summary.page_count,
        batch_id=batch_id,
        promoted=summary.promoted,
        message=summary.message,
    )


def _failure_status(exc: Exception, *, incomplete: bool) -> tuple[str, int]:
    name = type(exc).__name__
    if isinstance(exc, SchemaError) or name in {
        "PermanentHttpError",
        "InvalidJsonError",
        "ResponseShapeError",
    }:
        return "failed", 4
    if name == "TransientHttpError":
        return "failed", 1
    if incomplete or name in {"IncompleteRequestError", "PaginationError"}:
        return "incomplete", 3
    return "failed", 1


def _page_dicts(pages: list[PageTrace]) -> list[dict[str, int]]:
    return [{"offset": page.offset, "limit": page.limit, "returned": page.returned} for page in pages]
