"""Review corrections. Fixtures are synthetic. They are not DK1 history."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib.pyplot as plt
import pandas as pd
import pytest

import dk1_power.research.chapters as chapters
from dk1_power.data.timestamps import expected_utc_interval_starts, wall_time_in_copenhagen
from dk1_power.research.chapters import (
    OUTPUT_SCHEMA,
    _caption,
    _complete_calendar_hours,
    _cutoff,
    chapter_measurement,
    chapter_residual,
    format_utc,
    run_all,
    run_chapter,
)
from dk1_power.research.plotting import diurnal_lines, diurnal_profiles
from dk1_power.research.samples import latest_complete_local_day
from dk1_power.research.studies import field_availability, six_category_composition, year_to_date_energy
from tests.unit.test_research_runtime import _synthetic_extract


def test_latest_complete_local_day_skips_a_partial_final_day() -> None:
    day_27 = date(2026, 11, 27)
    day_28 = date(2026, 11, 28)
    complete = expected_utc_interval_starts(day_27, timedelta(hours=1))
    first_hour = expected_utc_interval_starts(day_28, timedelta(hours=1))[:1]
    local = wall_time_in_copenhagen(first_hour[0])
    assert local.date() == day_28
    assert local.hour == 0
    assert latest_complete_local_day([*complete, *first_hour]) == day_27
    assert len(expected_utc_interval_starts(date(2026, 3, 29), timedelta(hours=1))) == 23
    assert len(expected_utc_interval_starts(date(2026, 10, 25), timedelta(hours=1))) == 25
    spring = expected_utc_interval_starts(date(2026, 3, 29), timedelta(hours=1))
    autumn = expected_utc_interval_starts(date(2026, 10, 25), timedelta(hours=1))
    assert latest_complete_local_day(spring) == date(2026, 3, 29)
    assert latest_complete_local_day(spring[:-1]) is None
    assert latest_complete_local_day(autumn) == date(2026, 10, 25)
    assert latest_complete_local_day(autumn[:-1]) is None


def test_ytd_cutoff_uses_the_complete_day_and_keeps_gap_flags() -> None:
    day_27 = date(2026, 11, 27)
    hours = expected_utc_interval_starts(day_27, timedelta(hours=1))
    rows = []
    for instant in (*hours, *expected_utc_interval_starts(date(2026, 11, 28), timedelta(hours=1))[:1]):
        local = wall_time_in_copenhagen(instant)
        rows.append(
            {
                "hour_utc": instant,
                "local_date": local.date(),
                "local_year": local.year,
                "sample_role": "examined",
                "offshore_mwh": 2.0,
            }
        )
    panel = pd.DataFrame(rows)
    assert _cutoff(panel) == day_27
    table = year_to_date_energy(panel, day_27)
    offshore = table.loc[table["column"] == "offshore_mwh"].iloc[0]
    assert offshore["cutoff_month_day"] == "11-27"
    assert not bool(offshore["annualised"])
    assert int(offshore["missing_hours"]) > 0
    assert not bool(offshore["complete_window"])
    assert offshore["coverage"] < 1


def test_caption_uses_the_hours_passed_in() -> None:
    hours = pd.DataFrame(
        {
            "local_date": [date(2020, 1, 1), date(2025, 12, 31)],
            "hour_utc": [datetime(2019, 12, 31, 23, tzinfo=UTC), datetime(2025, 12, 31, 23, tzinfo=UTC)],
        }
    )
    text = _caption(
        "Reported generation in complete local years",
        "Energy",
        hours,
        "GWh",
        source="Energinet settlement, DK1",
        note="Partial years are omitted.",
    )
    assert "2020-01-01" in text and "2025-12-31" in text
    assert "n=2" in text
    assert "60792" not in text
    assert "58441" not in text
    assert "2026-11-28" not in text
    partial = pd.DataFrame(
        {
            "local_year": [2024],
            "local_date": [date(2024, 6, 1)],
            "hour_utc": [datetime(2024, 6, 1, tzinfo=UTC)],
        }
    )
    assert _complete_calendar_hours(partial).empty


def test_diurnal_profiles_keep_sample_roles_apart(tmp_path: Path) -> None:
    rows = []
    for role, level in (("development", 10.0), ("validation", 4.0), ("examined", 1.0)):
        for hour in range(24):
            rows.append(
                {
                    "column": "offshore_mwh",
                    "sample_role": role,
                    "local_hour": hour,
                    "mean_mwh": level + hour / 100,
                }
            )
    profile = pd.DataFrame(rows)
    lines = diurnal_lines(profile)
    assert [role for _column, role, _series in lines] == ["development", "validation", "examined"]
    for _column, _role, series in lines:
        assert list(series.index) == list(range(24))
        assert series.notna().all()
    hour_zero = {role: float(series.loc[0]) for _column, role, series in lines}
    assert hour_zero["development"] == 10.0
    assert hour_zero["examined"] == 1.0
    path = tmp_path / "02_diurnal.png"
    assert diurnal_profiles(profile, path, "Synthetic diurnal profiles. Not a DK1 finding.")
    image = plt.imread(path)
    assert image.shape[0] > 200 and image.shape[1] > 400
    profile.loc[len(profile)] = {
        "column": "offshore_mwh",
        "sample_role": "development",
        "local_hour": 0,
        "mean_mwh": 99.0,
    }
    with pytest.raises(ValueError, match="exactly one"):
        diurnal_profiles(profile, tmp_path / "duplicate.png", "caption")
    assert not (tmp_path / "duplicate.png").exists()


def test_energy_share_differs_from_the_mean_hourly_share() -> None:
    columns = (
        "offshore_mwh",
        "onshore_mwh",
        "solar_size_mwh",
        "central_power_mwh",
        "local_power_mwh",
        "commercial_power_mwh",
    )
    rows = []
    for hour, offshore in ((0, 1.0), (1, 100.0)):
        row = {column: 1.0 for column in columns}
        row["offshore_mwh"] = offshore
        row["local_year"] = 2024
        row["sample_role"] = "development"
        row["hour_utc"] = datetime(2024, 6, 1, hour, tzinfo=UTC)
        rows.append(row)
    table = six_category_composition(pd.DataFrame(rows)).iloc[0]
    mean_share = float(table["mean_hourly_share_offshore_mwh"])
    energy_share = float(table["energy_share_offshore_mwh"])
    assert mean_share == pytest.approx((1 / 6 + 100 / 105) / 2)
    assert energy_share == pytest.approx(101 / 111)
    assert mean_share != pytest.approx(energy_share)
    assert table["annual_composition"] == "energy_share"
    assert bool(table["not_total_domestic_generation"])


def test_field_availability_lists_unknown_production_once() -> None:
    panel = pd.DataFrame(
        {
            "hour_utc": [datetime(2024, 1, 1, tzinfo=UTC)],
            "unknown_prod_mwh": [0.2],
            "offshore_mwh": [1.0],
        }
    )
    table = field_availability(panel, ("unknown_prod_mwh", "offshore_mwh", "unknown_prod_mwh"))
    assert list(table["column"]) == ["unknown_prod_mwh", "offshore_mwh"]


def test_schema_matches_generated_names() -> None:
    tables = OUTPUT_SCHEMA["tables"]
    assert "04_capture.csv" not in tables
    assert "04_capture_sample.csv" in tables
    assert "03_zone_price_by_year.csv" in tables
    assert "annualised" not in tables["02_annual_energy.csv"]
    assert "missing_hours" in tables["02_ytd_energy.csv"]
    assert "energy_share" in tables["02_six_category_composition.csv"]
    assert "quarter-hour" in OUTPUT_SCHEMA["units"]["price_quarter_hour"].lower()
    assert OUTPUT_SCHEMA["schema_version"] == "phase2a-review-1"


def test_generated_timestamp_is_utc() -> None:
    local = datetime(2026, 11, 28, 0, 0, tzinfo=ZoneInfo("Europe/Copenhagen"))
    text = format_utc(local)
    assert text.startswith("2026-11-27T23:00:00")
    assert text.endswith("+00:00")


def test_annual_zone_bins_keep_years_separate(tmp_path: Path) -> None:
    extract = _synthetic_extract()
    catalog = chapters._catalog(extract)
    chapter_residual(extract, tmp_path, catalog)
    table = pd.read_csv(tmp_path / "tables" / "03_zone_price_by_year.csv")
    assert set(table["local_year"]) >= {2024, 2025, 2026}
    counts = table.groupby("local_year")["n"].sum()
    assert int(counts.min()) > 0
    pooled = pd.read_csv(tmp_path / "tables" / "03_zone_price_bins.csv")
    assert int(pooled["n"].sum()) == int(table["n"].sum())
    assert "report_quantiles" in table.columns


def test_measurement_does_not_duplicate_unknown_production(tmp_path: Path) -> None:
    extract = _synthetic_extract()
    catalog = chapters._catalog(extract)
    chapter_measurement(extract, tmp_path, catalog)
    fields = pd.read_csv(tmp_path / "tables" / "01_field_availability.csv")
    assert int((fields["column"] == "unknown_prod_mwh").sum()) == 1


def test_missing_warehouse_returns_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> None:
        raise FileNotFoundError("No warehouse")

    monkeypatch.setattr(chapters, "load_extract", missing)
    assert run_all() == 1
    assert run_chapter(2) == 1


def test_failed_run_removes_a_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chapters, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(chapters, "load_extract", _synthetic_extract)

    def fail(*_args: object, **_kwargs: object) -> None:
        (tmp_path / "manifest.json").write_text('{"ok": true}\n', encoding="utf-8")
        raise RuntimeError("chapter failed")

    monkeypatch.setattr(chapters, "chapter_measurement", fail)
    with pytest.raises(RuntimeError, match="chapter failed"):
        run_all()
    assert not (tmp_path / "manifest.json").exists()


def test_one_chapter_preserves_other_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chapters, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(chapters, "load_extract", _synthetic_extract)
    kept = tmp_path / "tables" / "02_annual_energy.csv"
    kept.parent.mkdir(parents=True)
    kept.write_text("keep\n", encoding="utf-8")
    (tmp_path / "figures").mkdir()
    assert run_chapter(6) == 0
    assert kept.read_text(encoding="utf-8") == "keep\n"
    assert (tmp_path / "tables" / "06_price_by_year.csv").is_file()
