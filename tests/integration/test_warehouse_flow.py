"""Local ingest, upsert, failed batch, and rebuild. HTTP is mocked."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

import httpx

from dk1_power.config import Settings
from dk1_power.data.client import EnerginetClient
from dk1_power.data.ingestion import ingest_dataset
from dk1_power.data.schemas import spec_for
from dk1_power.data.storage import Warehouse
from tests.fixtures.synthetic import (
    elspot_record,
    metadata_payload,
    settlement_day,
    settlement_record,
)

SETTLEMENT = spec_for("ProductionConsumptionSettlement")
ELSPOT = spec_for("Elspotprices")
START = date(2024, 6, 15)
END = date(2024, 6, 16)


class Catalog:
    """SYNTHETIC API. ``total`` is always the page limit, which is misleading."""

    def __init__(self, spec, records, *, status: int = 200) -> None:
        self.spec = spec
        self.records = records
        self.status = status
        self.dataset_calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/meta/"):
            return httpx.Response(200, json=metadata_payload(self.spec))
        self.dataset_calls += 1
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "synthetic failure"})
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        page = self.records[offset : offset + limit]
        return httpx.Response(200, json={"total": limit, "limit": limit, "records": page})


def _client(settings: Settings, handler: Catalog) -> EnerginetClient:
    return EnerginetClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleeper=lambda _seconds: None,
        clock=lambda: 0.0,
    )


def _window_records() -> list[dict[str, object]]:
    inside = settlement_day(START)
    outside = settlement_record(datetime(2024, 6, 14, 20, tzinfo=UTC))
    return inside + [outside]


def test_ingest_is_idempotent_and_keeps_revisions(settings: Settings) -> None:
    records = _window_records()
    handler = Catalog(SETTLEMENT, records)
    with Warehouse(settings) as warehouse, _client(settings, handler) as client:
        first = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=SETTLEMENT,
            mode="historical",
            start=START,
            end=END,
        )
        assert first.status == "success"
        assert first.exit_code == 0
        assert first.record_count == 24
        assert first.page_count == 3
        assert "Excluded 1" in first.message
        assert warehouse.table_counts()["settlement_hour"] == 24

        second = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=SETTLEMENT,
            mode="historical",
            start=START,
            end=END,
        )
        assert second.status == "success"
        assert warehouse.table_counts()["settlement_hour"] == 24
        assert len(warehouse.complete_snapshots(SETTLEMENT.name)) == 2

        revised = settlement_day(START)
        revised[0]["CentralPowerMWh"] = 123.0
        revised_handler = Catalog(SETTLEMENT, revised)
        with _client(settings, revised_handler) as revised_client:
            third = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=revised_client,
                spec=SETTLEMENT,
                mode="historical",
                start=START,
                end=END,
            )
        assert third.promoted is True
        stored = warehouse.fetch_all("settlement_hour")
        assert any(row["central_power_mwh"] == 123.0 for row in stored)
        assert all(row["central_power_mwh"] in {1.5, 123.0} for row in stored)

        from dk1_power.data.storage import read_raw_records

        preserved_original = False
        for snapshot in warehouse.complete_snapshots(SETTLEMENT.name):
            preserved = read_raw_records(snapshot.observations_path)
            if preserved and all(row["CentralPowerMWh"] == 1.5 for row in preserved):
                preserved_original = True
        assert preserved_original

        warehouse.con.execute("DELETE FROM settlement_hour")
        rebuilt = warehouse.rebuild_dataset(SETTLEMENT.name)
        assert rebuilt == 24
        rebuilt_rows = warehouse.fetch_all("settlement_hour")
        assert any(row["central_power_mwh"] == 123.0 for row in rebuilt_rows)
        assert any(row["retrieval_batch_id"] == third.batch_id for row in rebuilt_rows)


def test_permanent_error_and_page_guard_do_not_promote(settings: Settings) -> None:
    records = _window_records()
    with Warehouse(settings) as warehouse:
        ok = Catalog(SETTLEMENT, settlement_day(START))
        with _client(settings, ok) as client:
            seeded = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=SETTLEMENT,
                mode="historical",
                start=START,
                end=END,
            )
        assert seeded.promoted is True
        failed = Catalog(SETTLEMENT, records, status=400)
        with _client(settings, failed) as client:
            summary = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=SETTLEMENT,
                mode="historical",
                start=START,
                end=END,
            )
        assert summary.status == "failed"
        assert summary.exit_code == 4
        assert summary.promoted is False
        assert warehouse.table_counts()["settlement_hour"] == 24

        guarded = replace(settings, max_pages=1, page_limit=10)
        partial = Catalog(SETTLEMENT, records)
        with _client(guarded, partial) as client:
            incomplete = ingest_dataset(
                settings=guarded,
                warehouse=warehouse,
                client=client,
                spec=SETTLEMENT,
                mode="historical",
                start=START,
                end=END,
            )
        assert incomplete.status == "incomplete"
        assert incomplete.exit_code == 3
        assert incomplete.promoted is False
        assert partial.dataset_calls == 1
        batches = {row["retrieval_batch_id"] for row in warehouse.fetch_all("settlement_hour")}
        assert incomplete.batch_id not in batches
        incomplete_manifests = [
            path
            for path in (settings.raw_dir / SETTLEMENT.name).glob("*/manifest.json")
            if incomplete.batch_id is not None and incomplete.batch_id in path.parts
        ]
        assert incomplete_manifests
        text = incomplete_manifests[0].read_text(encoding="utf-8")
        assert '"status": "incomplete"' in text


def test_validated_elspot_window_is_not_downloaded_again(settings: Settings) -> None:
    """A discontinued window is skipped only after every required hour is stored."""

    from datetime import timedelta

    from dk1_power.data.timestamps import expected_utc_interval_starts

    start = date(2024, 6, 15)
    end = date(2024, 6, 16)
    records = [
        elspot_record(instant, 40.0 + index)
        for index, instant in enumerate(expected_utc_interval_starts(start, timedelta(hours=1)))
    ]
    assert len(records) == 24
    handler = Catalog(ELSPOT, records)
    with Warehouse(settings) as warehouse, _client(settings, handler) as client:
        first = ingest_dataset(
            settings=settings,
            warehouse=warehouse,
            client=client,
            spec=ELSPOT,
            mode="historical",
            start=start,
            end=end,
        )
        assert first.status == "success"
        assert first.coverage_status == "validated"
        assert first.promoted is True
        assert first.record_count == 24
        assert handler.dataset_calls == 3

        class Exploding:
            def __call__(self, request: httpx.Request) -> httpx.Response:
                raise AssertionError("validated Elspot coverage was downloaded again")

        with EnerginetClient(settings, transport=httpx.MockTransport(Exploding())) as client:
            second = ingest_dataset(
                settings=settings,
                warehouse=warehouse,
                client=client,
                spec=ELSPOT,
                mode="historical",
                start=start,
                end=end,
            )
        assert second.status == "skipped"
        assert second.coverage_status == "validated"
        assert second.promoted is False
        assert "not downloaded" in second.message
