"""Pagination guards. The response field ``total`` is not a stop condition."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.errors import PaginationError
from tests.fixtures.synthetic import elspot_record

HOUR = datetime(2025, 9, 30, 21, tzinfo=UTC)


def records(count: int, start_hour: int = 0) -> list[dict[str, object]]:
    return [
        elspot_record(HOUR.replace(hour=0) + timedelta(hours=index), float(index))
        for index in range(start_hour, start_hour + count)
    ]


class Pages:
    def __init__(self, pages: list[list[dict[str, object]]], *, total: str = "limit") -> None:
        self.pages = pages
        self.total_mode = total
        self.offsets: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        self.offsets.append(offset)
        if offset == 0:
            batch = self.pages[0]
        elif len(self.pages) > 1 and offset == limit:
            batch = self.pages[1]
        elif len(self.pages) > 2 and offset == 2 * limit:
            batch = self.pages[2]
        else:
            batch = []
        reported = limit if self.total_mode == "limit" else len(batch)
        return httpx.Response(200, json={"total": reported, "limit": limit, "records": batch})


def paginate(settings: Settings, handler: Pages, **kwargs: object) -> object:
    client = EnerginetClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleeper=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    with client:
        return client.paginate(
            "Elspotprices",
            params={"sort": "HourUTC"},
            key_fields=("HourUTC", "PriceArea"),
            limit=int(kwargs.get("limit", 2)),
            max_pages=int(kwargs.get("max_pages", 10)),
        )


def test_multiple_pages_ignore_misleading_total(settings: Settings) -> None:
    first = records(2)
    second = records(2, start_hour=2)
    handler = Pages([first, second], total="limit")
    batch = paginate(settings, handler, limit=2)
    assert handler.offsets == [0, 2, 4]
    assert len(batch.records) == 4  # type: ignore[attr-defined]
    assert batch.complete is True  # type: ignore[attr-defined]


def test_short_final_page(settings: Settings) -> None:
    handler = Pages([records(2), records(1, start_hour=2)])
    batch = paginate(settings, handler, limit=2)
    assert handler.offsets == [0, 2]
    assert len(batch.records) == 3  # type: ignore[attr-defined]


def test_full_page_then_empty_page(settings: Settings) -> None:
    handler = Pages([records(2), []])
    batch = paginate(settings, handler, limit=2)
    assert handler.offsets == [0, 2]
    assert len(batch.records) == 2  # type: ignore[attr-defined]
    assert batch.complete is True  # type: ignore[attr-defined]


def test_repeated_page(settings: Settings) -> None:
    same = records(2)
    handler = Pages([same, same])
    with pytest.raises(PaginationError, match="repeated"):
        paginate(settings, handler, limit=2)


def test_conflicting_duplicate_keys(settings: Settings) -> None:
    first = records(1)
    conflict = elspot_record(HOUR.replace(hour=0), 99.0)
    handler = Pages([[first[0], conflict]])
    with pytest.raises(PaginationError, match="conflicting"):
        paginate(settings, handler, limit=2)


def test_duplicate_key_on_later_page(settings: Settings) -> None:
    first = records(2)
    repeated = [first[0]]
    handler = Pages([first, repeated])
    with pytest.raises(PaginationError, match="duplicate|no progress|repeated"):
        paginate(settings, handler, limit=2)


def test_forecast_sort_uses_the_complete_source_key() -> None:
    from dk1_power.data.schemas import DATASETS
    from tests.fixtures.synthetic import forecast_record

    forecast = DATASETS["Forecasts_Hour"]
    assert forecast.sort == "HourUTC,PriceArea,ForecastType"
    assert forecast.sort == ",".join(forecast.key_fields)
    instant = datetime(2024, 6, 15, 10, tzinfo=UTC)
    solar = forecast_record(instant, "Solar")
    offshore = forecast_record(instant, "Offshore Wind")
    assert solar["HourUTC"] == offshore["HourUTC"]
    hour_only = (solar["HourUTC"],)
    assert hour_only == (offshore["HourUTC"],)
    assert (offshore["HourUTC"], offshore["PriceArea"], offshore["ForecastType"]) < (
        solar["HourUTC"],
        solar["PriceArea"],
        solar["ForecastType"],
    )
    for spec in DATASETS.values():
        assert spec.sort == ",".join(spec.key_fields)
        assert "desc" not in spec.sort


def test_later_page_failure_keeps_the_first_page(settings: Settings) -> None:
    from dk1_power.data.errors import IncompleteRequestError, InvalidJsonError, PermanentHttpError, TransientHttpError

    first = records(2)
    cases = [
        (httpx.Response(400, json={"message": "bad"}), PermanentHttpError),
        (httpx.Response(500, json={"message": "down"}), TransientHttpError),
        (httpx.Response(429, content=b"wait", headers={"Retry-After": "1000"}), IncompleteRequestError),
        (httpx.Response(200, content=b"not-json"), InvalidJsonError),
        (httpx.ConnectError("connection refused"), TransientHttpError),
    ]
    for failure, expected in cases:
        responses: list[httpx.Response | Exception] = [
            httpx.Response(200, json={"total": 2, "records": first, "limit": 2})
        ]
        if isinstance(failure, Exception):
            responses.extend([httpx.ConnectError("connection refused") for _ in range(4)])
        elif failure.status_code == 500:
            responses.extend([httpx.Response(500, json={"message": "down"}) for _ in range(4)])
        else:
            responses.append(failure)

        class Script:
            def __init__(self, items: list[httpx.Response | Exception]) -> None:
                self.items = items
                self.sorts: list[str] = []

            def __call__(self, request: httpx.Request) -> httpx.Response:
                self.sorts.append(request.url.params.get("sort", ""))
                item = self.items.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        script = Script(list(responses))
        client = EnerginetClient(
            settings,
            transport=httpx.MockTransport(script),
            sleeper=lambda _seconds: None,
            clock=lambda: 0.0,
        )
        with client, pytest.raises(PaginationError) as caught:
            client.paginate(
                "Elspotprices",
                params={"sort": "HourUTC,PriceArea"},
                key_fields=("HourUTC", "PriceArea"),
                limit=2,
                max_pages=5,
            )
        assert type(caught.value.cause) is expected
        assert len(caught.value.records) == 2
        assert caught.value.pages[0]["returned"] == 2
        assert caught.value.records[0]["HourUTC"] == first[0]["HourUTC"]


def test_missing_records_array_keeps_the_first_page(settings: Settings) -> None:
    from dk1_power.data.errors import ResponseShapeError

    first = records(2)

    class Shape:
        def __call__(self, request: httpx.Request) -> httpx.Response:
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            if offset == 0:
                return httpx.Response(200, json={"total": limit, "records": first, "limit": limit})
            return httpx.Response(200, json={"total": limit, "limit": limit})

    with pytest.raises(PaginationError) as caught:
        paginate(settings, Shape(), limit=2, max_pages=5)
    assert type(caught.value.cause) is ResponseShapeError
    assert len(caught.value.records) == 2
    assert caught.value.pages[0]["returned"] == 2
    assert "records" in str(caught.value.cause)


def test_maximum_page_guard_is_not_success(settings: Settings) -> None:
    handler = Pages([records(2), records(2, start_hour=2)])
    with pytest.raises(PaginationError, match="maximum page"):
        paginate(settings, handler, limit=2, max_pages=1)
    assert handler.offsets == [0]
