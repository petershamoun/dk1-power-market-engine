"""Regression tests for the Phase 1B data-integrity corrections."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.errors import SnapshotExistsError, StaleAnalyticalDataError
from dk1_power.data.ingestion import PARTIAL_COVERAGE_EXIT, ingest_dataset
from dk1_power.data.quality import run_validation
from dk1_power.data.schemas import spec_for
from dk1_power.data.storage import Warehouse, read_raw_records
from dk1_power.data.timestamps import COPENHAGEN, expected_utc_interval_starts
from dk1_power.data.transforms import analytical_freshness, require_fresh_analytical, run_transform
from tests.fixtures.synthetic import elspot_record, forecast_record, metadata_payload, quarter_record
from tests.integration.test_warehouse_flow import Catalog, _client

ELSPOT = spec_for("Elspotprices")
SETTLEMENT = spec_for("ProductionConsumptionSettlement")
DAY_AHEAD = spec_for("DayAheadPrices")
FORECAST = spec_for("Forecasts_Hour")
AS_OF = datetime(2026, 12, 7, 12, tzinfo=COPENHAGEN)


def _hours(day: date) -> list[datetime]:
    return expected_utc_interval_starts(day, timedelta(hours=1))


def _elspot_day(day: date, price: float = 40.0) -> list[dict[str, object]]:
    return [elspot_record(instant, price + index) for index, instant in enumerate(_hours(day))]


def _ingest(settings, warehouse, spec, records, start, end, *, as_of=AS_OF, force: bool = False):
    handler = Catalog(spec, records)
    with _client(settings, handler) as client:
        summary = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=spec,
            mode="historical",
            start=start,
            end=end,
            as_of=as_of,
            force=force,
        )
    return summary, handler


def test_partial_elspot_day_is_not_treated_as_complete(settings: Settings) -> None:
    day = date(2024, 6, 15)
    hours = _hours(day)
    cases = {
        "one observation": [elspot_record(hours[0], 10.0)],
        "missing first hour": [elspot_record(instant, 10.0) for instant in hours[1:]],
        "missing last hour": [elspot_record(instant, 10.0) for instant in hours[:-1]],
        "empty response": [],
    }
    for name, records in cases.items():
        case_settings = replace(settings, data_dir=settings.data_dir / name.replace(" ", "-"))
        with Warehouse(case_settings) as warehouse:
            summary, handler = _ingest(case_settings, warehouse, ELSPOT, records, day, day + timedelta(days=1))
            assert summary.coverage_status == "partial", name
            assert summary.status == "partial", name
            assert summary.exit_code == PARTIAL_COVERAGE_EXIT, name
            assert summary.promoted is (len(records) > 0), name
            calls_after_first = handler.dataset_calls
            again, handler_again = _ingest(case_settings, warehouse, ELSPOT, records, day, day + timedelta(days=1))
            assert again.status != "skipped", name
            assert handler_again.dataset_calls == calls_after_first > 0, name


def test_entirely_missing_boundary_day_is_detected(settings: Settings) -> None:
    first = date(2024, 6, 15)
    second = date(2024, 6, 16)
    with Warehouse(settings) as warehouse:
        summary, _handler = _ingest(
            settings,
            warehouse,
            ELSPOT,
            _elspot_day(second),
            first,
            second + timedelta(days=1),
        )
        assert summary.coverage_status == "partial"
        issues = run_validation(warehouse, detected_at=AS_OF, as_of=AS_OF)
        missing = [
            issue for issue in issues if issue.issue_type == "missing_delivery_interval" and issue.severity == "error"
        ]
        assert len(missing) == 24
        assert all(issue.delivery_utc is not None and issue.delivery_utc < _hours(second)[0] for issue in missing)


def test_dst_days_and_discontinued_edges(settings: Settings) -> None:
    spring = date(2024, 3, 31)
    autumn = date(2024, 10, 27)
    assert len(_hours(spring)) == 23
    assert len(_hours(autumn)) == 25
    with Warehouse(settings) as warehouse:
        for day, count in ((spring, 23), (autumn, 25)):
            summary, _handler = _ingest(settings, warehouse, ELSPOT, _elspot_day(day), day, day + timedelta(days=1))
            assert summary.coverage_status == "validated"
            assert summary.record_count == count

            class Exploding:
                def __call__(self, request: httpx.Request) -> httpx.Response:
                    raise AssertionError("validated DST coverage was downloaded again")

            with EnerginetClient(settings, transport=httpx.MockTransport(Exploding())) as client:
                skipped = ingest_dataset(
                    settings=settings,
                    warehouse=warehouse,
                    client=client,
                    spec=ELSPOT,
                    mode="historical",
                    start=day,
                    end=day + timedelta(days=1),
                    as_of=AS_OF,
                )
            assert skipped.status == "skipped"

        class ExplodingAfter:
            def __call__(self, request: httpx.Request) -> httpx.Response:
                raise AssertionError("post-discontinuation window was downloaded")

        with EnerginetClient(settings, transport=httpx.MockTransport(ExplodingAfter())) as client:
            outside = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=ELSPOT,
                mode="historical",
                start=date(2025, 10, 1),
                end=date(2025, 10, 2),
                as_of=AS_OF,
            )
        assert outside.status == "skipped"
        assert outside.coverage_status == "expected_unavailable"

        last = date(2025, 9, 30)
        spanning, _handler = _ingest(
            settings,
            warehouse,
            ELSPOT,
            _elspot_day(last, 90.0),
            last,
            date(2025, 10, 2),
        )
        assert spanning.coverage_status == "validated"
        assert spanning.record_count == 24


def test_settlement_delay_is_not_a_blocking_gap(settings: Settings) -> None:
    recent = date(2026, 12, 1)
    old = date(2026, 10, 1)
    with Warehouse(settings) as warehouse:
        recent_summary, _handler = _ingest(settings, warehouse, SETTLEMENT, [], recent, recent + timedelta(days=1))
        assert recent_summary.coverage_status == "expected_unavailable"
        assert recent_summary.exit_code == 0
        recent_issues = run_validation(warehouse, detected_at=AS_OF, as_of=AS_OF)
        assert not any(issue.severity == "error" for issue in recent_issues)
        assert any(issue.expectation == "expected_unpublished" for issue in recent_issues)

        old_summary, _handler = _ingest(settings, warehouse, SETTLEMENT, [], old, old + timedelta(days=1))
        assert old_summary.coverage_status == "partial"
        assert old_summary.exit_code == PARTIAL_COVERAGE_EXIT
        old_issues = run_validation(warehouse, detected_at=AS_OF, as_of=AS_OF)
        old_errors = [
            issue
            for issue in old_issues
            if issue.dataset == "ProductionConsumptionSettlement" and issue.severity == "error"
        ]
        assert len(old_errors) == 24


def test_unrequested_day_between_two_windows_is_not_missing(settings: Settings) -> None:
    first = date(2024, 6, 15)
    third = date(2024, 6, 17)
    with Warehouse(settings) as warehouse:
        _ingest(settings, warehouse, ELSPOT, _elspot_day(first), first, first + timedelta(days=1))
        _ingest(settings, warehouse, ELSPOT, _elspot_day(third), third, third + timedelta(days=1))
        issues = run_validation(warehouse, detected_at=AS_OF, as_of=AS_OF)
        assert not any(
            issue.issue_type == "missing_delivery_interval" and issue.severity == "error" for issue in issues
        )


def test_later_page_failure_is_stored_and_not_promoted(settings: Settings) -> None:
    day = date(2024, 6, 15)
    records = _elspot_day(day)
    failures = [
        (429, 3, "incomplete"),
        (500, 1, "failed"),
        (400, 4, "failed"),
    ]

    class Failing:
        def __init__(self, status: int) -> None:
            self.status = status
            self.calls = 0

        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/meta/"):
                return httpx.Response(200, json=metadata_payload(ELSPOT))
            self.calls += 1
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            if offset == 0:
                return httpx.Response(200, json={"total": limit, "records": records[:limit], "limit": limit})
            headers = {"Retry-After": "1000"} if self.status == 429 else {}
            return httpx.Response(self.status, json={"message": "page failed"}, headers=headers)

    for status, exit_code, summary_status in failures:
        handler = Failing(status)
        with Warehouse(settings) as warehouse, _client(settings, handler) as client:
            summary = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=ELSPOT,
                mode="historical",
                start=day,
                end=day + timedelta(days=1),
                as_of=AS_OF,
            )
        assert summary.exit_code == exit_code
        assert summary.status == summary_status
        assert summary.promoted is False
        assert summary.record_count == settings.page_limit
        stored = read_raw_records(settings.raw_dir / ELSPOT.name / summary.batch_id / "observations.parquet")
        assert len(stored) == settings.page_limit
        manifest = (settings.raw_dir / ELSPOT.name / summary.batch_id / "manifest.json").read_text(encoding="utf-8")
        assert '"status": "incomplete"' in manifest
        assert '"promotion_status": "not_promoted"' in manifest


def test_invalid_json_on_later_page_preserves_records(settings: Settings) -> None:
    day = date(2024, 6, 15)
    records = _elspot_day(day)

    class BadJson:
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/meta/"):
                return httpx.Response(200, json=metadata_payload(ELSPOT))
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            if offset == 0:
                return httpx.Response(200, json={"records": records[:limit], "limit": limit, "total": limit})
            return httpx.Response(200, content=b"not-json")

    with Warehouse(settings) as warehouse, _client(settings, BadJson()) as client:
        summary = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=ELSPOT,
            mode="historical",
            start=day,
            end=day + timedelta(days=1),
            as_of=AS_OF,
        )
    assert summary.exit_code == 4
    assert summary.promoted is False
    assert summary.record_count == settings.page_limit


def test_forecast_rows_are_stored_in_full_key_order(settings: Settings) -> None:
    instant = datetime(2024, 6, 15, 10, tzinfo=UTC)
    solar = forecast_record(instant, "Solar", day_ahead=1.0)
    offshore = forecast_record(instant, "Offshore Wind", day_ahead=2.0)
    seen: list[str] = []

    class Ordered:
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/meta/"):
                return httpx.Response(200, json=metadata_payload(FORECAST))
            seen.append(request.url.params["sort"])
            return httpx.Response(
                200,
                json={"total": 2, "limit": 10, "records": [solar, offshore]},
            )

    with Warehouse(settings) as warehouse, _client(settings, Ordered()) as client:
        summary = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=FORECAST,
            mode="historical",
            start=date(2024, 6, 15),
            end=date(2024, 6, 16),
            as_of=AS_OF,
        )
        stored = read_raw_records(settings.raw_dir / FORECAST.name / summary.batch_id / "observations.parquet")
        assert [row["ForecastType"] for row in stored] == ["Offshore Wind", "Solar"]
        assert len(warehouse.fetch_all("forecast_hour")) == 2
    assert seen == ["HourUTC,PriceArea,ForecastType"]


def test_metadata_snapshot_matches_its_hash(settings: Settings) -> None:
    day = date(2024, 6, 15)
    with Warehouse(settings) as warehouse:
        summary, _handler = _ingest(settings, warehouse, ELSPOT, _elspot_day(day), day, day + timedelta(days=1))
    import json

    from dk1_power.data.metadata import metadata_hash

    path = settings.raw_dir / ELSPOT.name / summary.batch_id / "metadata.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    manifest = json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
    assert metadata_hash(document) == manifest["metadata_hash"]


def test_raw_success_and_failed_promotion_are_distinct(settings: Settings) -> None:
    day = date(2024, 6, 15)
    with Warehouse(settings) as warehouse:
        first, _handler = _ingest(settings, warehouse, ELSPOT, _elspot_day(day, 10.0), day, day + timedelta(days=1))
        assert first.promoted is True
        original = (settings.raw_dir / ELSPOT.name / first.batch_id / "observations.parquet").read_bytes()
        with pytest.raises(SnapshotExistsError, match="not overwritten"):
            warehouse.write_raw_snapshot(
                ELSPOT,
                batch_id=first.batch_id,
                retrieved_at=datetime(2026, 12, 7, tzinfo=UTC),
                records=_elspot_day(day, 99.0),
                excluded=[],
                status="complete",
                metadata_hash="abc",
                metadata_last_update=None,
                extra_columns=[],
                local_start=day,
                local_end_exclusive=day + timedelta(days=1),
                request={},
                pages=[],
                message="must not replace",
            )
        assert (settings.raw_dir / ELSPOT.name / first.batch_id / "observations.parquet").read_bytes() == original

        def fail_promote(*_args, **_kwargs):
            raise RuntimeError("analytical write failed")

        warehouse.promote = fail_promote  # type: ignore[method-assign]
        revised = [elspot_record(instant, 99.0) for instant in _hours(day)]
        second, _handler = _ingest(settings, warehouse, ELSPOT, revised, day, day + timedelta(days=1), force=True)
        assert second.status == "failed"
        assert second.exit_code == 1
        assert second.promoted is False
        failed_path = settings.raw_dir / ELSPOT.name / second.batch_id / "observations.parquet"
        failed_hash = hashlib.sha256(failed_path.read_bytes()).hexdigest()
        assert read_raw_records(failed_path)[0]["SpotPriceEUR"] == 99.0
        manifest = (failed_path.parent / "manifest.json").read_text(encoding="utf-8")
        assert '"promotion_status": "failed"' in manifest
        assert hashlib.sha256(failed_path.read_bytes()).hexdigest() == failed_hash
        rows = warehouse.fetch_all("elspot_hour")
        assert rows
        assert all(row["spot_price_eur"] != 99.0 for row in rows)
        rebuilt = warehouse.rebuild_dataset(ELSPOT.name)
        rebuilt_rows = warehouse.fetch_all("elspot_hour")
        assert rebuilt == 24
        assert all(row["spot_price_eur"] != 99.0 for row in rebuilt_rows)
        assert read_raw_records(failed_path)[0]["SpotPriceEUR"] == 99.0


def test_pending_snapshot_is_recovered_by_rebuild(settings: Settings) -> None:
    day = date(2024, 6, 15)
    records = _elspot_day(day, 7.0)
    with Warehouse(settings) as warehouse:
        warehouse.write_raw_snapshot(
            ELSPOT,
            batch_id="interrupted",
            retrieved_at=datetime(2026, 12, 7, tzinfo=UTC),
            records=records,
            excluded=[],
            status="complete",
            metadata_hash="abc",
            metadata_last_update=None,
            extra_columns=[],
            local_start=day,
            local_end_exclusive=day + timedelta(days=1),
            request={},
            pages=[],
            message="process stopped before promotion",
            promotion_status="pending",
            coverage_status="validated",
        )
        assert warehouse.table_counts()["elspot_hour"] == 0
        assert warehouse.rebuild_dataset(ELSPOT.name) == 24
        assert warehouse.fetch_all("elspot_hour")[0]["retrieval_batch_id"] == "interrupted"


def test_source_revision_stales_derived_prices_until_transform(settings: Settings) -> None:
    day = date(2024, 6, 15)
    with Warehouse(settings) as warehouse:
        _ingest(settings, warehouse, ELSPOT, _elspot_day(day, 10.0), day, day + timedelta(days=1))
        run_transform(warehouse, settings, built_at=datetime(2026, 12, 7, tzinfo=UTC))
        assert analytical_freshness(warehouse)["price_hour_eur"] == "current"
        assert analytical_freshness(warehouse)["settlement_diagnostics"] == "current"
        require_fresh_analytical(warehouse, "price_hour_eur")

        class Denied:
            def __call__(self, request: httpx.Request) -> httpx.Response:
                if request.url.path.startswith("/meta/"):
                    return httpx.Response(200, json=metadata_payload(ELSPOT))
                return httpx.Response(400, json={"message": "no"})

        with _client(settings, Denied()) as client:
            failed = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=ELSPOT,
                mode="historical",
                start=day,
                end=day + timedelta(days=1),
                as_of=AS_OF,
                force=True,
            )
        assert failed.promoted is False
        assert failed.status == "failed"
        assert analytical_freshness(warehouse)["price_hour_eur"] == "current"

        _ingest(
            settings,
            warehouse,
            ELSPOT,
            _elspot_day(day, 99.0),
            day,
            day + timedelta(days=1),
            force=True,
        )
        assert analytical_freshness(warehouse)["price_hour_eur"] == "stale"
        with pytest.raises(StaleAnalyticalDataError, match="stale"):
            require_fresh_analytical(warehouse, "price_hour_eur")
        run_transform(warehouse, settings, built_at=datetime(2026, 12, 7, 1, tzinfo=UTC))
        assert analytical_freshness(warehouse)["price_hour_eur"] == "current"
        require_fresh_analytical(warehouse, "price_hour_eur")
        prices = warehouse.fetch_all("price_hour_eur")
        assert any(row["price_eur"] == 99.0 for row in prices)


def test_day_ahead_contradiction_is_preserved_and_not_promoted(settings: Settings) -> None:
    instant = datetime(2025, 10, 1, 0, tzinfo=UTC)
    first = quarter_record(instant, 10.0)
    second = quarter_record(instant, 12.0)
    second["TimeDK"] = "2025-10-01T05:00:00"
    with Warehouse(settings) as warehouse:
        summary, _handler = _ingest(
            settings,
            warehouse,
            DAY_AHEAD,
            [first, second],
            date(2025, 10, 1),
            date(2025, 10, 2),
        )
    assert summary.exit_code == 4
    assert summary.promoted is False
    stored = read_raw_records(settings.raw_dir / DAY_AHEAD.name / summary.batch_id / "observations.parquet")
    assert len(stored) == 2
    assert {row["TimeDK"] for row in stored} == {first["TimeDK"], second["TimeDK"]}


def test_missing_records_array_preserves_the_first_page(settings: Settings) -> None:
    day = date(2024, 6, 15)
    records = _elspot_day(day)

    class MissingRecords:
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/meta/"):
                return httpx.Response(200, json=metadata_payload(ELSPOT))
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            if offset == 0:
                return httpx.Response(200, json={"records": records[:limit], "limit": limit, "total": limit})
            return httpx.Response(200, json={"total": limit, "limit": limit})

    with Warehouse(settings) as warehouse, _client(settings, MissingRecords()) as client:
        summary = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=ELSPOT,
            mode="historical",
            start=day,
            end=day + timedelta(days=1),
            as_of=AS_OF,
        )
    assert summary.exit_code == 4
    assert summary.promoted is False
    stored = read_raw_records(settings.raw_dir / ELSPOT.name / summary.batch_id / "observations.parquet")
    assert len(stored) == settings.page_limit


def test_fresh_warehouse_rebuild_keeps_a_missing_boundary_day(settings: Settings) -> None:
    first = date(2024, 6, 15)
    second = date(2024, 6, 16)
    end = second + timedelta(days=1)
    with Warehouse(settings) as warehouse:
        summary, _handler = _ingest(settings, warehouse, ELSPOT, _elspot_day(second), first, end)
        assert summary.exit_code == PARTIAL_COVERAGE_EXIT
        raw = settings.raw_dir / ELSPOT.name / summary.batch_id / "observations.parquet"
        original = raw.read_bytes()
    for path in settings.warehouse_path.parent.glob(settings.warehouse_path.name + "*"):
        path.unlink()
    with Warehouse(settings) as fresh:
        assert fresh.recorded_windows(ELSPOT.name) == []
        assert fresh.rebuild_dataset(ELSPOT.name) == 24
        assert (first, end) in fresh.recorded_windows(ELSPOT.name)
        issues = run_validation(fresh, detected_at=AS_OF, as_of=AS_OF)
        missing = [
            issue for issue in issues if issue.issue_type == "missing_delivery_interval" and issue.severity == "error"
        ]
        assert len(missing) == 24
    assert raw.read_bytes() == original
