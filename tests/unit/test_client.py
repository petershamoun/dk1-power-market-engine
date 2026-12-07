"""API client behaviour. HTTP is mocked."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.errors import (
    IncompleteRequestError,
    InvalidJsonError,
    PermanentHttpError,
    ResponseShapeError,
    TransientHttpError,
)
from tests.fixtures.synthetic import elspot_record, metadata_payload, spec

ELSPOT = spec("Elspotprices")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Sleeper:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.slept: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock.now += seconds


class Script:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client(settings: Settings, script: Script, clock: Clock | None = None) -> EnerginetClient:
    used = clock or Clock()
    return EnerginetClient(
        settings,
        transport=httpx.MockTransport(script),
        sleeper=Sleeper(used),
        clock=used,
        rng=random.Random(0),
    )


def json_response(payload: object, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers)


def test_metadata_and_success(settings: Settings) -> None:
    payload = metadata_payload(ELSPOT)
    record = elspot_record(datetime(2025, 9, 30, 21, tzinfo=UTC), 92.54)
    script = Script(
        [
            json_response(payload),
            json_response({"total": 1, "records": [record], "limit": 1}),
        ]
    )
    with client(settings, script) as api:
        meta = api.get_metadata("Elspotprices")
        page = api.get_json("/dataset/Elspotprices", {"limit": 1, "offset": 0})
    assert meta["datasetName"] == "Elspotprices"
    assert page["records"][0]["SpotPriceEUR"] == 92.54
    assert len(script.requests) == 2


def test_invalid_json(settings: Settings) -> None:
    script = Script([httpx.Response(200, content=b"not-json")])
    with client(settings, script) as api, pytest.raises(InvalidJsonError):
        api.get_json("/dataset/Elspotprices")


def test_permanent_4xx_is_not_retried(settings: Settings) -> None:
    script = Script([json_response({"message": "bad filter"}, status=400)])
    with client(settings, script) as api, pytest.raises(PermanentHttpError) as caught:
        api.get_json("/dataset/Elspotprices")
    assert caught.value.status_code == 400
    assert len(script.requests) == 1


def test_transient_5xx_then_success(settings: Settings) -> None:
    clock = Clock()
    script = Script(
        [
            json_response({"message": "unavailable"}, status=503),
            json_response({"records": [{"HourUTC": "2025-09-30T21:00:00"}]}),
        ]
    )
    with client(settings, script, clock) as api:
        payload = api.get_json("/dataset/Elspotprices")
    assert payload["records"][0]["HourUTC"].endswith("21:00:00")
    assert len(script.requests) == 2
    assert clock.now == pytest.approx(0.5)


def test_transient_5xx_exhausts_attempts(settings: Settings) -> None:
    script = Script([json_response({"message": "down"}, status=500) for _ in range(4)])
    with client(settings, script) as api, pytest.raises(TransientHttpError):
        api.get_json("/dataset/Elspotprices")
    assert len(script.requests) == 4


def test_429_honours_retry_after_and_is_not_empty(settings: Settings) -> None:
    clock = Clock()
    record = elspot_record(datetime(2025, 9, 30, 21, tzinfo=UTC), -4.0)
    script = Script(
        [
            httpx.Response(
                429,
                content=b'{"records":[]}',
                headers={"Retry-After": "2", "Content-Type": "application/json"},
            ),
            json_response({"total": 0, "records": [record]}),
        ]
    )
    with client(settings, script, clock) as api:
        payload = api.get_json("/dataset/Elspotprices")
    assert payload["records"][0]["SpotPriceEUR"] == -4.0
    assert clock.now == pytest.approx(2.0)
    assert len(script.requests) == 2


def test_retry_after_beyond_budget_stops_without_sleep(settings: Settings) -> None:
    tight = Settings(
        data_dir=settings.data_dir,
        min_interval_seconds=0,
        backoff_jitter_ratio=0,
        max_retry_seconds=5,
        max_attempts=4,
    )
    clock = Clock()
    sleeper = Sleeper(clock)
    script = Script(
        [
            httpx.Response(
                429,
                content=b"Rate limit is exceeded. Try again in 1000 seconds.",
                headers={"Retry-After": "1000"},
            )
        ]
    )
    api = EnerginetClient(
        tight,
        transport=httpx.MockTransport(script),
        sleeper=sleeper,
        clock=clock,
    )
    with api, pytest.raises(IncompleteRequestError) as caught:
        api.get_json("/dataset/Elspotprices")
    assert caught.value.status_code == 429
    assert sleeper.slept == []
    assert len(script.requests) == 1
    assert "not treated as empty" in str(caught.value).lower() or "not retried" in str(caught.value).lower()


def test_retry_after_http_date(settings: Settings) -> None:
    clock = Clock()
    when = (datetime.now(UTC) + timedelta(seconds=3)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    script = Script(
        [
            httpx.Response(429, content=b"wait", headers={"Retry-After": when}),
            json_response({"records": [{"ok": True}]}),
        ]
    )
    with client(settings, script, clock) as api:
        payload = api.get_json("/meta/dataset/Elspotprices")
    assert payload["records"][0]["ok"] is True
    assert clock.now == pytest.approx(3, abs=1.5)


def test_limit_zero_is_rejected(settings: Settings) -> None:
    script = Script([])
    with client(settings, script) as api, pytest.raises(ValueError, match="limit=0"):
        api.paginate("Elspotprices", params={}, key_fields=("HourUTC",), limit=0)


def test_response_must_be_object(settings: Settings) -> None:
    script = Script([httpx.Response(200, content=json.dumps([1, 2]).encode())])
    with client(settings, script) as api, pytest.raises(ResponseShapeError):
        api.get_json("/dataset/Elspotprices")
