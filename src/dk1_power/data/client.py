"""Sequential HTTPX client for the Energinet Data Service.

Requests are paced. Transient HTTP 5xx responses and network errors use
bounded exponential backoff with jitter. HTTP 429 waits for Retry-After when
that wait still fits in the retry budget. A Retry-After that exceeds the
remaining budget stops the request. Permanent HTTP 4xx responses are not
retried. HTTP 429 is never treated as an empty dataset.

Pagination uses a bounded limit and offset. The response field ``total`` is
not a termination condition: the Phase 1A audit observed it equal the page
size, and a later bounded request observed it equal the match count.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from dk1_power.config import Settings
from dk1_power.data.errors import (
    EnerginetError,
    IncompleteRequestError,
    InvalidJsonError,
    PaginationError,
    PermanentHttpError,
    ResponseShapeError,
    TransientHttpError,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {408, 500, 502, 503, 504}
Clock = Callable[[], float]
Sleeper = Callable[[float], None]


@dataclass(frozen=True)
class PageTrace:
    offset: int
    limit: int
    returned: int


@dataclass(frozen=True)
class PageBatch:
    records: list[dict[str, Any]]
    pages: list[PageTrace]
    complete: bool


class EnerginetClient:
    """Reusable client. Pass ``transport`` in tests so no network is used."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleeper: Sleeper = time.sleep,
        clock: Clock = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.settings = settings
        self._sleeper = sleeper
        self._clock = clock
        self._rng = rng or random.Random()
        self._last_request_at: float | None = None
        timeout = httpx.Timeout(
            connect=settings.connect_timeout_seconds,
            read=settings.read_timeout_seconds,
            write=settings.read_timeout_seconds,
            pool=settings.connect_timeout_seconds,
        )
        self._http = httpx.Client(
            base_url=settings.base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json",
                "User-Agent": "dk1-power-market-engine/0.1",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> EnerginetClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def get_metadata(self, dataset: str) -> dict[str, Any]:
        payload = self.get_json(f"/meta/dataset/{dataset}")
        if not isinstance(payload, dict):
            raise ResponseShapeError("metadata response is not a JSON object")
        return payload

    def get_json(
        self,
        path: str,
        params: Mapping[str, str | int] | None = None,
    ) -> dict[str, Any]:
        """GET a JSON object, applying the retry policy."""

        query = dict(params or {})
        started = self._clock()
        deadline = started + self.settings.max_retry_seconds
        attempt = 0
        while True:
            attempt += 1
            self._pace()
            try:
                response = self._http.get(path, params=query)
            except httpx.TimeoutException as exc:
                self._retry_or_stop(
                    attempt=attempt,
                    deadline=deadline,
                    path=path,
                    reason=f"timeout: {exc}",
                    status_code=None,
                )
                continue
            except httpx.TransportError as exc:
                self._retry_or_stop(
                    attempt=attempt,
                    deadline=deadline,
                    path=path,
                    reason=f"transport error: {exc}",
                    status_code=None,
                )
                continue

            status = response.status_code
            self._log(path, status, attempt, query)
            if status == 429:
                self._handle_rate_limit(response, attempt, deadline, path)
                continue
            if status in _RETRYABLE_STATUS:
                self._retry_or_stop(
                    attempt=attempt,
                    deadline=deadline,
                    path=path,
                    reason=f"HTTP {status}",
                    status_code=status,
                )
                continue
            if 400 <= status < 500:
                raise PermanentHttpError(
                    f"permanent HTTP {status} for {path}: {response.text[:300]}",
                    status_code=status,
                    path=path,
                )
            if status >= 400:
                self._retry_or_stop(
                    attempt=attempt,
                    deadline=deadline,
                    path=path,
                    reason=f"HTTP {status}",
                    status_code=status,
                )
                continue
            return self._decode_object(response, path)

    def paginate(
        self,
        dataset: str,
        *,
        params: Mapping[str, str],
        key_fields: tuple[str, ...],
        limit: int | None = None,
        max_pages: int | None = None,
    ) -> PageBatch:
        """Read pages until a short or empty page.

        ``limit`` must be positive. ``limit=0`` is rejected. ``total`` is
        ignored for termination. A full page reserves the right to request
        the next page, so a full page that exhausts ``max_pages`` is an
        incomplete result rather than a successful download.
        """

        page_limit = self.settings.page_limit if limit is None else limit
        page_cap = self.settings.max_pages if max_pages is None else max_pages
        if page_limit <= 0:
            raise ValueError("limit must be positive; unrestricted limit=0 is not used")
        if page_cap <= 0:
            raise ValueError("max_pages must be positive")

        records: list[dict[str, Any]] = []
        pages: list[PageTrace] = []
        seen: dict[tuple[object, ...], str] = {}
        offset = 0
        previous_signature: tuple[tuple[object, ...], ...] | None = None

        while True:
            if len(pages) >= page_cap:
                raise PaginationError(
                    f"{dataset} reached the maximum page guard of {page_cap} before a short or empty page",
                    records=records,
                    pages=[_trace_dict(page) for page in pages],
                )
            query = dict(params)
            query["limit"] = str(page_limit)
            query["offset"] = str(offset)
            try:
                payload = self.get_json(f"/dataset/{dataset}", query)
                batch = _records(payload, dataset)
            except EnerginetError as exc:
                raise PaginationError(
                    f"{dataset} pagination stopped at offset {offset}: {exc}",
                    records=list(records),
                    pages=[_trace_dict(page) for page in pages],
                    cause=exc,
                ) from exc
            # ``total`` is read only so a misleading value is visible in logs.
            reported_total = payload.get("total")
            logger.info(
                "energinet_page",
                extra={
                    "dk1_event": {
                        "dataset": dataset,
                        "offset": offset,
                        "limit": page_limit,
                        "returned": len(batch),
                        "reported_total": reported_total,
                    }
                },
            )
            pages.append(PageTrace(offset=offset, limit=page_limit, returned=len(batch)))
            if not batch:
                return PageBatch(records=records, pages=pages, complete=True)

            signature = tuple(_source_key(record, key_fields) for record in batch)
            preserved = list(records) + list(batch)
            page_trace = [_trace_dict(page) for page in pages]
            if previous_signature is not None and signature == previous_signature:
                raise PaginationError(
                    f"{dataset} repeated a page at offset {offset}",
                    records=preserved,
                    pages=page_trace,
                )
            if signature and all(key in seen for key in signature):
                raise PaginationError(
                    f"{dataset} pagination made no progress at offset {offset}",
                    records=preserved,
                    pages=page_trace,
                )
            for record, key in zip(batch, signature, strict=True):
                canonical = _canonical(record)
                previous = seen.get(key)
                if previous is None:
                    seen[key] = canonical
                    continue
                if previous != canonical:
                    raise PaginationError(
                        f"{dataset} returned conflicting values for source key {key}",
                        records=preserved,
                        pages=page_trace,
                    )
                raise PaginationError(
                    f"{dataset} returned a duplicate source key {key}",
                    records=preserved,
                    pages=page_trace,
                )
            records.extend(batch)
            previous_signature = signature
            if len(batch) < page_limit:
                return PageBatch(records=records, pages=pages, complete=True)
            next_offset = offset + len(batch)
            if next_offset <= offset:
                raise PaginationError(
                    f"{dataset} pagination offset did not advance",
                    records=records,
                    pages=[_trace_dict(page) for page in pages],
                )
            offset = next_offset

    def _handle_rate_limit(
        self,
        response: httpx.Response,
        attempt: int,
        deadline: float,
        path: str,
    ) -> None:
        """Honour Retry-After, or stop when it does not fit the budget.

        The response body is not interpreted as a dataset page.
        """

        retry_after = _retry_after_seconds(response)
        remaining = deadline - self._clock()
        logger.warning(
            "energinet_rate_limited",
            extra={
                "dk1_event": {
                    "path": path,
                    "attempt": attempt,
                    "retry_after_seconds": retry_after,
                    "remaining_budget_seconds": remaining,
                }
            },
        )
        if attempt >= self.settings.max_attempts:
            raise IncompleteRequestError(
                f"HTTP 429 for {path} exhausted the attempt budget. The dataset was not empty.",
                status_code=429,
                path=path,
            )
        if retry_after is None or retry_after > remaining:
            raise IncompleteRequestError(
                f"HTTP 429 for {path}: Retry-After {retry_after} exceeds the remaining "
                f"retry budget of {remaining:.3f}s. The request was not retried and the "
                "dataset was not treated as empty.",
                status_code=429,
                path=path,
            )
        self._sleep(retry_after)

    def _retry_or_stop(
        self,
        *,
        attempt: int,
        deadline: float,
        path: str,
        reason: str,
        status_code: int | None,
    ) -> None:
        if attempt >= self.settings.max_attempts:
            raise TransientHttpError(
                f"{reason} for {path} after {attempt} attempts",
                status_code=status_code,
                path=path,
            )
        delay = self._backoff_delay(attempt)
        remaining = deadline - self._clock()
        if delay > remaining:
            raise IncompleteRequestError(
                f"{reason} for {path}: backoff {delay:.3f}s exceeds the remaining retry budget of {remaining:.3f}s",
                status_code=status_code,
                path=path,
            )
        logger.warning(
            "energinet_retry",
            extra={
                "dk1_event": {
                    "path": path,
                    "attempt": attempt,
                    "delay_seconds": delay,
                    "reason": reason,
                }
            },
        )
        self._sleep(delay)

    def _backoff_delay(self, attempt: int) -> float:
        raw = min(
            self.settings.backoff_max_seconds,
            self.settings.backoff_base_seconds * (2 ** (attempt - 1)),
        )
        ratio = self.settings.backoff_jitter_ratio
        if ratio <= 0:
            return raw
        return max(0.0, raw + self._rng.uniform(-raw * ratio, raw * ratio))

    def _pace(self) -> None:
        interval = self.settings.min_interval_seconds
        if interval <= 0 or self._last_request_at is None:
            self._last_request_at = self._clock()
            return
        elapsed = self._clock() - self._last_request_at
        if elapsed < interval:
            self._sleep(interval - elapsed)
        self._last_request_at = self._clock()

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._sleeper(seconds)

    def _decode_object(self, response: httpx.Response, path: str) -> dict[str, Any]:
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise InvalidJsonError(f"invalid JSON from {path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise ResponseShapeError(f"JSON from {path} is not an object")
        return payload

    def _log(self, path: str, status: int, attempt: int, params: Mapping[str, object]) -> None:
        logger.info(
            "energinet_request",
            extra={
                "dk1_event": {
                    "path": path,
                    "status": status,
                    "attempt": attempt,
                    "params": {key: params[key] for key in params},
                }
            },
        )


def _records(payload: Mapping[str, Any], dataset: str) -> list[dict[str, Any]]:
    if "records" not in payload:
        raise ResponseShapeError(f"{dataset} response has no records array")
    records = payload["records"]
    if not isinstance(records, list):
        raise ResponseShapeError(f"{dataset} records field is not an array")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ResponseShapeError(f"{dataset} record {index} is not an object")
    return records


def _source_key(record: Mapping[str, Any], key_fields: tuple[str, ...]) -> tuple[object, ...]:
    return tuple(record.get(field) for field in key_fields)


def _canonical(record: Mapping[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), default=str)


def _trace_dict(page: PageTrace) -> dict[str, int]:
    return {"offset": page.offset, "limit": page.limit, "returned": page.returned}


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None or raw.strip() == "":
        return None
    text = raw.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - datetime.now(UTC)).total_seconds())
    if seconds < 0:
        return None
    return seconds
