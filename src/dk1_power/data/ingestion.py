"""Historical, incremental, and revision ingestion.

Requests use complete Danish local calendar days, then keep records whose
UTC key falls in the matching half-open interval. A discontinued Elspot
window is skipped only when every required UTC interval in that window is
already in the analytical table, unless ``force`` is set. A response that
covers only part of the required grid is not marked complete.

Settlement revisions use a separate, longer window from the routine
incremental lookback. A failed or incomplete retrieval is stored as an
incomplete raw snapshot when any records were received, and it is not promoted.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient, PageTrace
from dk1_power.data.coverage import CoverageAssessment, assess_window
from dk1_power.data.errors import (
    EnerginetError,
    PaginationError,
    SchemaError,
)
from dk1_power.data.metadata import check_metadata, check_records
from dk1_power.data.metadata import metadata_hash as hash_metadata
from dk1_power.data.schemas import DatasetSpec
from dk1_power.data.storage import Provenance, Warehouse
from dk1_power.data.timestamps import (
    COPENHAGEN,
    TimestampParseError,
    danish_calendar_window,
    in_half_open,
    local_window_to_utc,
    parse_source_utc,
    subtract_months,
)

logger = logging.getLogger(__name__)


# Finished retrieval whose required historical intervals are absent.
# Publication delays and intervals outside the verified lifetime stay on exit 0.
PARTIAL_COVERAGE_EXIT = 5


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
    coverage_status: str = "not_assessed"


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
    as_of: datetime | None = None,
) -> IngestionSummary:
    if start >= end:
        raise ValueError("local end date must be after local start date")
    started = datetime.now(UTC)
    moment = as_of if as_of is not None else datetime.now(COPENHAGEN)
    run = run_id or str(uuid.uuid4())
    batch = batch_id or str(uuid.uuid4())
    if spec.discontinued and not force:
        existing = _stored_coverage(warehouse, spec, start, end, settings.price_area, moment)
        if existing.status in {"validated", "expected_unavailable"}:
            summary = IngestionSummary(
                dataset=spec.name,
                status="skipped",
                mode=mode,
                local_start=start,
                local_end_exclusive=end,
                coverage_status=existing.status,
                message=_skip_message(existing),
                exit_code=0,
            )
            _record(warehouse, summary, run, started, batch)
            return summary

    metadata_document: dict[str, Any] | None = None
    try:
        metadata_document = client.get_metadata(spec.name)
        checked = check_metadata(spec, metadata_document)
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
            metadata_document=metadata_document,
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
            metadata_document=metadata_document,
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
            metadata_document=metadata_document,
        )

    try:
        unexpected = check_records(
            spec,
            collected,
            extra_columns=checked.extra_columns,
            price_area=settings.price_area,
        )
        kept, excluded = _split_window(spec, collected, start, end)
        kept = _ordered(spec, kept)
        excluded = _ordered(spec, excluded)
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
            metadata_document=metadata_document,
        )

    extra_columns = list(checked.extra_columns) + [name for name in unexpected if name not in checked.extra_columns]
    retrieved_at = datetime.now(UTC)
    assessment: CoverageAssessment | None = None
    if spec.name == "Forecasts_Hour":
        coverage_status = "not_assessed"
        retrieval_status = "complete"
    else:
        assessment = assess_window(spec, start, end, _instants(spec, kept), as_of=moment)
        coverage_status = assessment.status
        retrieval_status = "complete" if assessment.status in {"validated", "expected_unavailable"} else "partial"
    message = _retrieval_message(
        spec,
        start,
        end,
        kept_count=len(kept),
        excluded_count=len(excluded),
        extra_columns=extra_columns,
        coverage_status=coverage_status,
        assessment=assessment,
    )
    warehouse.write_raw_snapshot(
        spec,
        batch_id=batch,
        retrieved_at=retrieved_at,
        records=kept,
        excluded=excluded,
        status=retrieval_status,
        metadata_hash=checked.metadata_hash,
        metadata_last_update=checked.last_metadata_update,
        extra_columns=extra_columns,
        local_start=start,
        local_end_exclusive=end,
        request=request_base,
        pages=pages,
        message=message,
        promotion_status="pending",
        coverage_status=coverage_status,
        metadata_document=metadata_document,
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
        warehouse.set_promotion_status(
            spec.name,
            batch,
            "promoted" if promoted else "not_promoted",
        )
    except Exception as exc:
        try:
            warehouse.set_promotion_status(
                spec.name,
                batch,
                "failed",
                message=f"Promotion failed and the analytical transaction was not committed: {exc}",
            )
        except OSError:
            message += " The promotion flag could not be updated."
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
            message=(
                f"Retrieval was stored and promotion failed. The analytical transaction was not committed: {exc}. "
                "The raw observations were left in place."
            ),
            exit_code=1,
            coverage_status=coverage_status,
        )
        _record(warehouse, summary, run, started, batch)
        return summary

    summary_status = "success" if retrieval_status == "complete" else "partial"
    exit_code = 0 if retrieval_status == "complete" else PARTIAL_COVERAGE_EXIT
    if exit_code == PARTIAL_COVERAGE_EXIT:
        message += (
            f" Exit code {PARTIAL_COVERAGE_EXIT}: required historical intervals are missing. "
            "Retrieved rows were promoted with partial status."
        )
    summary = IngestionSummary(
        dataset=spec.name,
        status=summary_status,
        mode=mode,
        local_start=start,
        local_end_exclusive=end,
        record_count=len(kept),
        page_count=len(pages),
        batch_id=batch,
        promoted=promoted,
        message=message,
        exit_code=exit_code,
        coverage_status=coverage_status,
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


def _stored_coverage(
    warehouse: Warehouse,
    spec: DatasetSpec,
    start: date,
    end: date,
    price_area: str,
    as_of: datetime,
) -> CoverageAssessment:
    window_start, window_end = local_window_to_utc(start, end)
    column = "hour_utc" if spec.step_minutes == 60 else "time_utc"
    observed = warehouse.observed_instants(spec.name, column, price_area, window_start, window_end)
    return assess_window(spec, start, end, observed, as_of=as_of)


def _skip_message(assessment: CoverageAssessment) -> str:
    if assessment.status == "validated":
        return (
            "Elspotprices coverage for this Danish-local window is already validated: "
            f"all {assessment.required_count} required UTC delivery intervals are in the analytical table. "
            "The discontinued dataset was not downloaded again."
        )
    return (
        "This Danish-local window has no required Elspotprices delivery intervals. "
        "Hours before 1999-07-01 local and hours after the DK1 final hour at "
        "2025-09-30 21:00 UTC are outside the verified lifetime. The dataset was not downloaded."
    )


def _retrieval_message(
    spec: DatasetSpec,
    start: date,
    end: date,
    *,
    kept_count: int,
    excluded_count: int,
    extra_columns: list[str],
    coverage_status: str,
    assessment: CoverageAssessment | None,
) -> str:
    message = (
        f"Retrieved {kept_count} {spec.name} rows for Danish-local [{start.isoformat()}, {end.isoformat()}). "
        f"Coverage status: {coverage_status}."
    )
    if assessment is not None and assessment.missing_required:
        message += (
            f" {len(assessment.missing_required)} of {assessment.required_count} required delivery "
            "intervals are absent. The window was not marked complete."
        )
    if assessment is not None and assessment.status == "expected_unavailable":
        message += " No required delivery interval falls in this window."
    if assessment is not None and assessment.missing_unpublished:
        message += (
            f" {len(assessment.missing_unpublished)} intervals are inside the publication delay "
            "or are not yet published, so they are not unexpected gaps."
        )
    if excluded_count:
        message += f" Excluded {excluded_count} rows outside the UTC window."
    if extra_columns:
        message += f" Extra columns kept in the raw snapshot: {', '.join(extra_columns)}."
    return message


def _instants(spec: DatasetSpec, records: list[dict[str, Any]]) -> set[datetime]:
    return {parse_source_utc(str(record[spec.utc_field])) for record in records}


def _ordered(spec: DatasetSpec, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(records, key=lambda record: tuple(str(record.get(field)) for field in spec.key_fields))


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
    metadata_document: dict[str, Any] | None = None,
) -> IngestionSummary:
    status, exit_code = _failure_status(exc, incomplete=incomplete)
    detail = exc.cause if isinstance(exc, PaginationError) and exc.cause is not None else exc
    message = (
        f"{spec.name} ingestion {status}: {type(detail).__name__}: {detail}. "
        "The retrieval was not promoted and was not reported as a complete success."
    )
    ordered = _ordered(spec, records)
    stored_hash = metadata_hash
    if metadata_document is not None and not stored_hash:
        stored_hash = hash_metadata(metadata_document)
    if ordered or metadata_document is not None:
        try:
            warehouse.write_raw_snapshot(
                spec,
                batch_id=batch_id,
                retrieved_at=datetime.now(UTC),
                records=ordered,
                excluded=[],
                status="incomplete",
                metadata_hash=stored_hash or "unavailable",
                metadata_last_update=metadata_last_update,
                extra_columns=extra_columns,
                local_start=start,
                local_end_exclusive=end,
                request=request,
                pages=pages,
                message=message,
                promotion_status="not_promoted",
                coverage_status="not_assessed",
                metadata_document=metadata_document,
            )
        except (TypeError, ValueError, SchemaError) as write_exc:
            message += f" The incomplete raw snapshot could not be written: {write_exc}."
    summary = IngestionSummary(
        dataset=spec.name,
        status=status,
        mode=mode,
        local_start=start,
        local_end_exclusive=end,
        record_count=len(ordered),
        page_count=len(pages),
        batch_id=batch_id if ordered or metadata_document is not None else None,
        promoted=False,
        message=message,
        exit_code=exit_code,
    )
    _record(warehouse, summary, run_id, started, batch_id if ordered or metadata_document is not None else None)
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
        coverage_status=summary.coverage_status,
    )


def _failure_status(exc: Exception, *, incomplete: bool) -> tuple[str, int]:
    origin = exc.cause if isinstance(exc, PaginationError) and exc.cause is not None else exc
    name = type(origin).__name__
    if isinstance(origin, SchemaError) or name in {
        "PermanentHttpError",
        "InvalidJsonError",
        "ResponseShapeError",
    }:
        return "failed", 4
    if name == "TransientHttpError":
        return "failed", 1
    if name == "IncompleteRequestError" or isinstance(exc, PaginationError) or incomplete:
        return "incomplete", 3
    return "failed", 1


def _page_dicts(pages: list[PageTrace]) -> list[dict[str, int]]:
    return [{"offset": page.offset, "limit": page.limit, "returned": page.returned} for page in pages]
