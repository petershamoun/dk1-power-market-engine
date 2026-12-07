"""Parquet snapshots and DuckDB upserts. No network."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from dk1_power.config import Settings
from dk1_power.data.errors import SchemaError
from dk1_power.data.schemas import spec_for
from dk1_power.data.storage import Provenance, Warehouse, read_raw_records
from tests.fixtures.synthetic import (
    elspot_record,
    forecast_record,
    local_text,
    settlement_record,
    utc_text,
)

INSTANT = datetime(2024, 6, 15, 10, tzinfo=UTC)
PROVENANCE = Provenance(
    batch_id="batch-1",
    retrieved_at=datetime(2026, 12, 7, 12, tzinfo=UTC),
    metadata_hash="abc",
    metadata_last_update="2026-10-29T07:57:19",
)


def test_parquet_round_trip_preserves_nulls(settings: Settings) -> None:
    spec = spec_for("ProductionConsumptionSettlement")
    record = settlement_record(INSTANT, overrides={"ExchangeGB_MWh": None, "CommercialPowerMWh": 0.0})
    with Warehouse(settings) as warehouse:
        snapshot = warehouse.write_raw_snapshot(
            spec,
            batch_id="raw-1",
            retrieved_at=PROVENANCE.retrieved_at,
            records=[record],
            excluded=[],
            status="complete",
            metadata_hash="abc",
            metadata_last_update=PROVENANCE.metadata_last_update,
            extra_columns=[],
            local_start=date(2024, 6, 15),
            local_end_exclusive=date(2024, 6, 16),
            request={"filter": "synthetic"},
            pages=[{"offset": 0, "limit": 10, "returned": 1}],
            message="synthetic",
        )
    loaded = read_raw_records(snapshot.observations_path)
    assert loaded[0]["ExchangeGB_MWh"] is None
    assert loaded[0]["CommercialPowerMWh"] == 0.0
    assert loaded[0]["HourUTC"] == utc_text(INSTANT)
    assert loaded[0]["HourDK"] == local_text(INSTANT)
    assert loaded[0]["ExchangeGE_MWh"] == 1.5


def test_duckdb_persists_and_upserts(settings: Settings) -> None:
    spec = spec_for("Elspotprices")
    first = elspot_record(INSTANT, -12.5)
    revised = elspot_record(INSTANT, -8.0)
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [first], PROVENANCE)
        warehouse.promote(
            spec,
            [revised],
            Provenance(
                batch_id="batch-2",
                retrieved_at=datetime(2026, 12, 7, 13, tzinfo=UTC),
                metadata_hash="def",
                metadata_last_update=None,
            ),
        )
        rows = warehouse.fetch_all("elspot_hour")
        assert warehouse.table_counts()["elspot_hour"] == 1
    assert rows[0]["spot_price_eur"] == -8.0
    assert rows[0]["retrieval_batch_id"] == "batch-2"
    reopened = Warehouse(settings)
    try:
        assert reopened.table_counts()["elspot_hour"] == 1
    finally:
        reopened.close()


def test_repeated_local_hours_are_both_kept(settings: Settings) -> None:
    autumn_a = datetime(2024, 10, 27, 0, tzinfo=UTC)
    autumn_b = datetime(2024, 10, 27, 1, tzinfo=UTC)
    assert local_text(autumn_a) == local_text(autumn_b)
    spec = spec_for("Elspotprices")
    with Warehouse(settings) as warehouse:
        warehouse.promote(
            spec,
            [elspot_record(autumn_a, 82.23), elspot_record(autumn_b, 80.43)],
            PROVENANCE,
        )
        rows = warehouse.fetch_all("elspot_hour")
    assert len(rows) == 2
    assert {row["hour_dk"] for row in rows} == {local_text(autumn_a)}
    assert {row["spot_price_eur"] for row in rows} == {82.23, 80.43}


def test_revision_snapshots_and_rebuild(settings: Settings) -> None:
    spec = spec_for("ProductionConsumptionSettlement")
    original = settlement_record(INSTANT, addend=2.0)
    revised = settlement_record(INSTANT, addend=3.0)
    with Warehouse(settings) as warehouse:
        warehouse.write_raw_snapshot(
            spec,
            batch_id="old",
            retrieved_at=datetime(2026, 12, 1, tzinfo=UTC),
            records=[original],
            excluded=[],
            status="complete",
            metadata_hash="old",
            metadata_last_update=None,
            extra_columns=[],
            local_start=date(2024, 6, 15),
            local_end_exclusive=date(2024, 6, 16),
            request={},
            pages=[],
            message="first retrieval",
        )
        warehouse.write_raw_snapshot(
            spec,
            batch_id="new",
            retrieved_at=datetime(2026, 12, 7, tzinfo=UTC),
            records=[revised],
            excluded=[],
            status="complete",
            metadata_hash="new",
            metadata_last_update=None,
            extra_columns=[],
            local_start=date(2024, 6, 15),
            local_end_exclusive=date(2024, 6, 16),
            request={},
            pages=[],
            message="revision",
        )
        warehouse.write_raw_snapshot(
            spec,
            batch_id="bad",
            retrieved_at=datetime(2026, 12, 8, tzinfo=UTC),
            records=[settlement_record(INSTANT, addend=9.0)],
            excluded=[],
            status="incomplete",
            metadata_hash="bad",
            metadata_last_update=None,
            extra_columns=[],
            local_start=date(2024, 6, 15),
            local_end_exclusive=date(2024, 6, 16),
            request={},
            pages=[],
            message="failed batch",
        )
        count = warehouse.rebuild_dataset(spec.name)
        rows = warehouse.fetch_all("settlement_hour")
    assert count == 1
    assert rows[0]["central_power_mwh"] == 3.0
    assert rows[0]["retrieval_batch_id"] == "new"
    old = read_raw_records(settings.raw_dir / spec.name / "old" / "observations.parquet")
    assert old[0]["CentralPowerMWh"] == 2.0


def test_failed_promote_does_not_replace_existing_row(settings: Settings) -> None:
    spec = spec_for("Elspotprices")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [elspot_record(INSTANT, 10.0)], PROVENANCE)
        with pytest.raises(SchemaError):
            warehouse.promote(
                spec,
                [
                    {
                        "HourUTC": "not-a-timestamp",
                        "HourDK": "x",
                        "PriceArea": "DK1",
                        "SpotPriceEUR": 1,
                        "SpotPriceDKK": 1,
                    }
                ],
                PROVENANCE,
            )
        rows = warehouse.fetch_all("elspot_hour")
    assert len(rows) == 1
    assert rows[0]["spot_price_eur"] == 10.0


def test_promote_rejects_two_spellings_of_one_utc_instant(settings: Settings) -> None:
    spec = spec_for("Elspotprices")
    plain = elspot_record(INSTANT, 10.0)
    zulu = elspot_record(INSTANT, 11.0)
    zulu["HourUTC"] = "2024-06-15T10:00:00Z"
    with Warehouse(settings) as warehouse:
        with pytest.raises(SchemaError, match="analytical UTC key"):
            warehouse.promote(spec, [plain, zulu], PROVENANCE)
        assert warehouse.table_counts()["elspot_hour"] == 0


def test_rebuild_keeps_one_row_for_equivalent_utc_spellings(settings: Settings) -> None:
    spec = spec_for("Elspotprices")
    plain = elspot_record(INSTANT, 10.0)
    zulu = elspot_record(INSTANT, 99.0)
    zulu["HourUTC"] = "2024-06-15T10:00:00Z"
    with Warehouse(settings) as warehouse:
        for batch_id, record, retrieved in (
            ("plain", plain, datetime(2026, 12, 7, 12, tzinfo=UTC)),
            ("zulu", zulu, datetime(2026, 12, 7, 13, tzinfo=UTC)),
        ):
            warehouse.write_raw_snapshot(
                spec,
                batch_id=batch_id,
                retrieved_at=retrieved,
                records=[record],
                excluded=[],
                status="complete",
                metadata_hash="abc",
                metadata_last_update=None,
                extra_columns=["synthetic"],
                local_start=date(2024, 6, 15),
                local_end_exclusive=date(2024, 6, 16),
                request={},
                pages=[],
                message="equivalent utc spelling",
                promotion_status="promoted",
                coverage_status="partial",
            )
        assert warehouse.rebuild_dataset(spec.name) == 1
        rows = warehouse.fetch_all("elspot_hour")
    assert len(rows) == 1
    assert rows[0]["spot_price_eur"] == 99.0
    assert rows[0]["retrieval_batch_id"] == "zulu"


def test_previous_schema_is_refused_and_raw_bytes_stay(tmp_path) -> None:
    import duckdb

    data = tmp_path / "data"
    settings = Settings(data_dir=data)
    settings.warehouse_path.parent.mkdir(parents=True)
    connection = duckdb.connect(str(settings.warehouse_path))
    connection.execute("CREATE TABLE ingestion_runs (run_id VARCHAR PRIMARY KEY, dataset VARCHAR)")
    connection.close()
    raw = settings.raw_dir / "Elspotprices" / "keep" / "observations.parquet"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"raw-snapshot-bytes")
    with pytest.raises(SchemaError, match="not deleted"):
        Warehouse(settings)
    assert raw.read_bytes() == b"raw-snapshot-bytes"


def test_forecast_issue_time_is_not_copied_onto_day_ahead(settings: Settings) -> None:
    spec = spec_for("Forecasts_Hour")
    record = forecast_record(INSTANT, "Offshore Wind", day_ahead=100.0, current=50.0)
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [record], PROVENANCE)
        row = warehouse.fetch_all("forecast_hour")[0]
    assert row["day_ahead_eligible_11h_d1"] is False
    assert row["day_ahead_verified_available_at"] is None
    assert row["day_ahead_scheduled_publication"] == "18:00 Europe/Copenhagen on D-1"
    assert row["forecast_day_ahead"] == 100.0
    assert row["timestamp_utc"] == record["TimestampUTC"]
    assert row["forecast_current_issued_at"] == datetime(2024, 6, 15, 10, 5, tzinfo=UTC)
    assert row["forecast_5_hour"] is None
