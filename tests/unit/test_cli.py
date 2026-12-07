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
