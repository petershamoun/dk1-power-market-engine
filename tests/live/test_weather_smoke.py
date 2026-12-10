"""One delivery day against the live dynamical.org archive.

Excluded from ``pytest -q``. The transfer budget is 50 MB, under the 300 MB
experimental cap. The full history is not requested.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pyarrow.compute as pc
import pytest

from dk1_power.weather_data.cli import main
from dk1_power.weather_data.store import WeatherLayout, read_index, read_snapshot

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        sys.platform != "linux",
        reason="reads /proc/net/dev to measure the transfer and runs on Linux",
    ),
]

REPORT = Path("/tmp/dk1-weather-smoke-report.json")


def _received_bytes() -> int:
    total = 0
    for line in Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]:
        name, rest = line.split(":", 1)
        if name.strip() == "lo":
            continue
        total += int(rest.split()[0])
    return total


def test_one_delivery_day_smoke(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = _received_bytes()
    code = main(
        [
            "--output",
            str(tmp_path),
            "--temp",
            str(tmp_path / "tmp"),
            "--cache",
            str(tmp_path / "cache"),
            "ingest",
            "--start",
            "2024-11-13",
            "--end",
            "2024-11-13",
            "--transfer-budget-mb",
            "50",
        ]
    )
    wire = _received_bytes() - before
    captured = capsys.readouterr()
    assert code == 0, captured.err
    summary = json.loads(captured.out)
    assert summary["completed"] == 1
    assert summary["bytes_transferred"] > 1_000_000
    assert summary["bytes_transferred"] < 50_000_000
    assert wire < 300_000_000
    assert summary["snapshot_id"]
    assert summary["dataset_version"].startswith("v0.")
    record = read_index(WeatherLayout(tmp_path))[0]
    assert record.published_at_utc == ""
    assert record.availability_track == "reconstructed"
    assert record.archive_snapshot_id == summary["snapshot_id"]
    assert record.archive_written_at_utc
    assert record.archive_written_at_utc != record.earliest_eligible_at_utc
    assert record.init_time_utc.startswith("2024-11-12T00:00:00")
    table = read_snapshot(Path(record.path))
    lead = pc.equal(table.column("lead_hours"), 24)
    lat = pc.equal(table.column("latitude"), np.float64(55.5))
    lon = pc.equal(table.column("longitude"), np.float64(7.75))
    point = table.filter(pc.and_(pc.and_(lead, lat), lon))
    assert point.num_rows == 1
    row = point.to_pylist()[0]
    assert row["wind_u_10m"] == pytest.approx(4.375, abs=0.05)
    assert row["temperature_2m"] == pytest.approx(10.9375, abs=0.05)
    assert row["downward_short_wave_radiation_flux_surface"] == pytest.approx(0.0, abs=0.05)
    lead0 = table.filter(pc.equal(table.column("lead_hours"), 0))
    shortwave0 = np.asarray(
        lead0.column("downward_short_wave_radiation_flux_surface").to_numpy(zero_copy_only=False),
        dtype=np.float64,
    )
    assert np.isnan(shortwave0).all()
    report = {
        "summary": summary,
        "wire_bytes": wire,
        "parquet_bytes": Path(record.path).stat().st_size,
        "sha256": record.sha256,
        "archive_written_at_utc": record.archive_written_at_utc,
        "earliest_eligible_at_utc": record.earliest_eligible_at_utc,
        "n_negative_hourly_shortwave": record.n_negative_hourly_shortwave,
        "n_nan_lead0_shortwave": record.n_nan_lead0_shortwave,
        "horns_rev_lead_24": {
            "wind_u_10m": row["wind_u_10m"],
            "temperature_2m": row["temperature_2m"],
            "shortwave_average": row["downward_short_wave_radiation_flux_surface"],
            "wind_speed_100m": row["wind_speed_100m"],
        },
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
