"""CLI exit codes and local commands. These tests do not call the network."""

from __future__ import annotations

from dk1_power.data.cli import main


def test_missing_ingest_mode_is_a_usage_error() -> None:
    assert main(["ingest", "--dataset", "Elspotprices"]) == 2


def test_revision_refresh_is_settlement_only() -> None:
    code = main(
        [
            "ingest",
            "--dataset",
            "DayAheadPrices",
            "--revision-months",
            "6",
        ]
    )
    assert code == 2


def test_end_before_start_is_rejected() -> None:
    code = main(
        [
            "ingest",
            "--dataset",
            "Elspotprices",
            "--start",
            "2025-10-01",
            "--end",
            "2025-09-30",
        ]
    )
    assert code == 2


def test_elspot_incremental_does_not_download(tmp_path, capsys) -> None:
    code = main(
        [
            "--data-dir",
            str(tmp_path),
            "ingest",
            "--dataset",
            "Elspotprices",
            "--incremental",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "discontinued" in captured.out.lower()
    assert "not polled" in captured.out.lower() or "not downloaded" in captured.out.lower()


def test_validate_exit_code_separates_blocking_errors_from_warnings(tmp_path, capsys) -> None:
    from datetime import UTC, date, datetime, timedelta

    from dk1_power.config import Settings
    from dk1_power.data.schemas import spec_for
    from dk1_power.data.storage import Provenance, Warehouse
    from dk1_power.data.timestamps import expected_utc_interval_starts
    from tests.fixtures.synthetic import elspot_record, settlement_day

    data = tmp_path / "warehouse-data"
    settings = Settings(data_dir=data)
    day = date(2010, 6, 15)
    hours = expected_utc_interval_starts(day, timedelta(hours=1))
    provenance = Provenance(
        batch_id="cli-fixture",
        retrieved_at=datetime(2026, 12, 7, tzinfo=UTC),
        metadata_hash="abc",
        metadata_last_update=None,
    )
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec_for("Elspotprices"), [elspot_record(hour, 20.0) for hour in hours[:-1]], provenance)
    code = main(["--data-dir", str(data), "validate"])
    captured = capsys.readouterr()
    assert code == 1
    assert "blocking_errors: 1" in captured.out
    assert "blocking errors are present" in captured.err

    warning_dir = tmp_path / "warning-data"
    warning_settings = Settings(data_dir=warning_dir)
    with Warehouse(warning_settings) as warehouse:
        warehouse.promote(
            spec_for("ProductionConsumptionSettlement"),
            settlement_day(day, overrides={"GridLossTransmissionMWh": 64000.0}),
            provenance,
        )
    warning_code = main(["--data-dir", str(warning_dir), "validate"])
    warning_out = capsys.readouterr().out
    assert warning_code == 0
    assert "blocking_errors: 0" in warning_out
    assert "type.suspicious_physical_value:" in warning_out
    assert "network: not used" in warning_out


def test_status_reports_missing_derived_data(tmp_path, capsys) -> None:
    code = main(["--data-dir", str(tmp_path / "status-data"), "status"])
    status = capsys.readouterr().out
    assert code == 0
    assert "derived.price_hour_eur: missing" in status
    assert "derived.settlement_diagnostics: missing" in status
    assert "network: not used" in status


def test_status_validate_and_transform_need_no_network(tmp_path, capsys) -> None:
    data = str(tmp_path)
    assert main(["--data-dir", data, "status"]) == 0
    status = capsys.readouterr().out
    assert "network: not used" in status
    assert "table.settlement_hour: 0" in status
    assert main(["--data-dir", data, "transform"]) == 0
    assert "network: not used" in capsys.readouterr().out
    assert main(["--data-dir", data, "validate"]) == 0
    assert "network: not used" in capsys.readouterr().out
    assert main(["--data-dir", data, "rebuild"]) == 0
    assert "network: not used" in capsys.readouterr().out
