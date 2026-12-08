"""Configurable historical chunks. HTTP in the ingest test is mocked."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from dk1_power.config import MAX_CHUNK_DAYS, Settings
from dk1_power.data.cli import main
from dk1_power.data.client import EnerginetClient
from dk1_power.data.ingestion import _chunks, ingest_dataset
from dk1_power.data.schemas import spec_for
from dk1_power.data.storage import Warehouse
from dk1_power.data.timestamps import local_window_to_utc
from tests.fixtures.synthetic import elspot_record, metadata_payload

ELSPOT = spec_for("Elspotprices")
QUARTER_START = date(2020, 7, 1)
QUARTER_END = date(2020, 10, 1)


def test_default_chunk_is_one_week() -> None:
    assert Settings().chunk_days == 7


def test_environment_sets_a_quarter_or_a_year(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DK1_CHUNK_DAYS", "92")
    assert Settings.from_env().chunk_days == 92
    monkeypatch.setenv("DK1_CHUNK_DAYS", "366")
    assert Settings.from_env().chunk_days == 366


def test_chunk_days_outside_one_year_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="1 through 366"):
        Settings(chunk_days=0)
    with pytest.raises(ValueError, match="1 through 366"):
        Settings(chunk_days=MAX_CHUNK_DAYS + 1)
    monkeypatch.setenv("DK1_CHUNK_DAYS", "1000")
    with pytest.raises(ValueError, match="1 through 366"):
        Settings.from_env()


def test_cli_rejects_an_oversized_chunk_without_a_request(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "ingest",
            "--dataset",
            "Elspotprices",
            "--start",
            "2021-01-01",
            "--end",
            "2022-01-01",
            "--chunk-days",
            "1000",
        ]
    )
    assert code == 2
    assert "1 through 366" in capsys.readouterr().err


def test_a_year_is_one_chunk_and_the_default_is_not() -> None:
    start = date(2020, 1, 1)
    end = date(2021, 1, 1)
    assert _chunks(start, end, 366) == [(start, end)]
    weekly = _chunks(start, end, 7)
    assert len(weekly) == 53
    assert weekly[0] == (date(2020, 1, 1), date(2020, 1, 8))
    assert weekly[-1] == (date(2020, 12, 30), date(2021, 1, 1))


def test_a_calendar_quarter_is_one_chunk() -> None:
    assert _chunks(QUARTER_START, QUARTER_END, 92) == [(QUARTER_START, QUARTER_END)]
    q1 = _chunks(date(2020, 1, 1), date(2020, 4, 1), 92)
    assert q1 == [(date(2020, 1, 1), date(2020, 4, 1))]


def _quarter_hours() -> list[datetime]:
    start, end = local_window_to_utc(QUARTER_START, QUARTER_END)
    hours: list[datetime] = []
    cursor = start
    while cursor < end:
        hours.append(cursor)
        cursor += timedelta(hours=1)
    return hours


class _OnePage:
    def __init__(self, records: list[dict[str, object]]) -> None:
        self.records = records
        self.dataset_calls = 0
        self.limits: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/meta/"):
            return httpx.Response(200, json=metadata_payload(ELSPOT))
        self.dataset_calls += 1
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        self.limits.append(limit)
        page = self.records[offset : offset + limit]
        return httpx.Response(200, json={"total": limit, "limit": limit, "records": page})


def test_quarter_window_is_one_bounded_page(tmp_path) -> None:
    hours = _quarter_hours()
    assert len(hours) == 92 * 24
    records = [elspot_record(hour, 25.0) for hour in hours]
    settings = Settings(
        data_dir=tmp_path,
        min_interval_seconds=0,
        backoff_jitter_ratio=0,
        backoff_base_seconds=0,
        page_limit=10_000,
        max_pages=5,
        chunk_days=92,
    )
    handler = _OnePage(records)
    with Warehouse(settings) as warehouse:
        client = EnerginetClient(
            settings,
            transport=httpx.MockTransport(handler),
            sleeper=lambda _seconds: None,
            clock=lambda: 0.0,
        )
        with client:
            summary = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=ELSPOT,
                mode="historical",
                start=QUARTER_START,
                end=QUARTER_END,
            )
        assert summary.status == "success"
        assert summary.promoted is True
        assert summary.coverage_status == "validated"
        assert summary.record_count == len(hours)
        assert summary.page_count == 1
        assert handler.dataset_calls == 1
        assert handler.limits == [10_000]
        stored = warehouse.fetch_all("elspot_hour")
        assert len(stored) == len(hours)
        assert stored[0]["hour_utc"].astimezone(UTC) == hours[0]
