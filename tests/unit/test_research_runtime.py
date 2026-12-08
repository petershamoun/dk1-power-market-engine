"""Runtime regressions for the research figures. Fixtures are synthetic, not DK1 history."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from dk1_power.research.chapters import (
    _catalog,
    chapter_capture,
    chapter_coupling,
    chapter_forecastability,
    chapter_measurement,
    chapter_prices,
    chapter_residual,
    chapter_structure,
)
from dk1_power.research.load import ResearchExtract
from dk1_power.research.panel import build_hourly_panel, build_price_panel
from dk1_power.research.plotting import autocorrelation_bars, autocorrelation_series, ytd_generation
from dk1_power.research.studies import PHYSICAL_LAGS, series_dependence
from tests.unit.test_research_panel import _price, _settlement


def _persistence_table() -> pd.DataFrame:
    """One offshore coefficient per sample role, the shape produced by the full warehouse.

    2020 stands in for the development block, 2025 for validation and 2026 for
    examined. The weekly coefficient for 2026 is missing. It stays missing.
    """

    rows: list[dict[str, object]] = []
    coefficients = {
        ("development", 2020): {1: 0.91, 24: 0.62, 168: 0.28},
        ("validation", 2025): {1: 0.84, 24: 0.51, 168: 0.17},
        ("examined", 2026): {1: 0.77, 24: 0.43, 168: None},
    }
    for (role, year), lags in coefficients.items():
        for lag, correlation in lags.items():
            rows.append(
                {
                    "sample_role": role,
                    "local_year": year,
                    "column": "offshore_mwh",
                    "lag_hours": lag,
                    "n_pairs": 0 if correlation is None else 1000,
                    "correlation": correlation,
                }
            )
        rows.append(
            {
                "sample_role": role,
                "local_year": year,
                "column": "offshore_mwh",
                "lag_hours": 2,
                "n_pairs": 1000,
                "correlation": 0.5,
            }
        )
    return pd.DataFrame(rows)


def test_autocorrelation_chart_keeps_each_role_and_renders(tmp_path: Path) -> None:
    table = _persistence_table()
    labels, by_lag = autocorrelation_series(table)
    assert labels == ["development", "validation", "examined"]
    assert by_lag[1] == [0.91, 0.84, 0.77]
    assert by_lag[24] == [0.62, 0.51, 0.43]
    assert by_lag[168][:2] == [0.28, 0.17]
    assert np.isnan(by_lag[168][2])
    assert 2 not in by_lag

    path = tmp_path / "07_offshore_persistence.png"
    assert autocorrelation_bars(table, path, "Synthetic persistence. Not a DK1 finding.")
    image = plt.imread(path)
    assert image.ndim == 3
    assert image.shape[0] > 200
    assert image.shape[1] > 400
    assert table.loc[table["local_year"] == 2026, "correlation"].isna().sum() == 1
    assert len(table) == 12


def test_unlabelled_duplicate_series_is_not_flattened(tmp_path: Path) -> None:
    """The full-sample failure mode: three roles stacked without a role column."""

    rows = []
    for correlation in (0.91, 0.84, 0.77):
        for lag in (1, 24, 168):
            rows.append({"column": "offshore_mwh", "lag_hours": lag, "correlation": correlation})
    table = pd.DataFrame(rows)
    path = tmp_path / "duplicate.png"
    with pytest.raises(ValueError, match="not averaged"):
        autocorrelation_bars(table, path, "caption")
    assert not path.exists()


def test_repeated_role_and_year_is_not_averaged() -> None:
    table = pd.DataFrame(
        [
            {
                "sample_role": "development",
                "local_year": 2020,
                "column": "offshore_mwh",
                "lag_hours": 1,
                "correlation": 0.2,
            },
            {
                "sample_role": "development",
                "local_year": 2024,
                "column": "offshore_mwh",
                "lag_hours": 1,
                "correlation": 0.9,
            },
        ]
    )
    with pytest.raises(ValueError, match="not averaged"):
        autocorrelation_series(table)


def test_ytd_duplicate_year_is_not_sent_to_matplotlib(tmp_path: Path) -> None:
    table = pd.DataFrame(
        {
            "local_year": [2024, 2024],
            "column": ["offshore_mwh", "offshore_mwh"],
            "energy_gwh": [1.0, 3.0],
        }
    )
    path = tmp_path / "ytd.png"
    with pytest.raises(ValueError, match="not averaged"):
        ytd_generation(table, path, "caption")
    assert not path.exists()


def test_ytd_unique_years_still_render(tmp_path: Path) -> None:
    table = pd.DataFrame(
        {
            "local_year": [2024, 2025, 2026, 2024, 2025, 2026],
            "column": ["offshore_mwh"] * 3 + ["onshore_mwh"] * 3,
            "energy_gwh": [1.0, 1.2, 0.4, 2.0, 2.1, 0.5],
        }
    )
    path = tmp_path / "ytd.png"
    assert ytd_generation(table, path, "Synthetic year-to-date chart. Not a DK1 finding.")
    assert path.stat().st_size > 1000


def _synthetic_extract() -> ResearchExtract:
    settlements: list[dict[str, object]] = []
    prices: list[dict[str, object]] = []
    for start in (
        datetime(2024, 3, 1, tzinfo=UTC),
        datetime(2025, 6, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    ):
        for hour in range(72):
            instant = start + timedelta(hours=hour)
            settlements.append(
                _settlement(
                    instant,
                    offshore_wind_ge_100mw_mwh=10.0 + (hour % 24) + hour / 10.0,
                    onshore_wind_ge_50kw_mwh=4.0 + (hour % 12),
                    solar_power_ge_40kw_mwh=float(hour % 24) / 10.0,
                )
            )
            prices.append(_price(instant, 30.0 + (hour % 7) - (20.0 if hour % 19 == 0 else 0.0)))
    prices.append(_price(datetime(2026, 4, 1, 12, tzinfo=UTC), 55.0))
    quarter_hour = datetime(2025, 10, 2, tzinfo=UTC)
    quarters = [
        {"time_utc": quarter_hour + timedelta(minutes=minute), "day_ahead_price_eur": price}
        for minute, price in ((0, 10.0), (15, -5.0), (30, 20.0), (45, 80.0))
    ]
    return ResearchExtract(
        panel=build_hourly_panel(settlements, prices),
        prices=build_price_panel(prices),
        quarters=quarters,
        issues=[],
        runs=[],
        freshness={"price_hour_eur": "current", "settlement_hour": "current"},
        retrieved_at_max=None,
    )


def test_series_dependence_labels_every_sample_role() -> None:
    extract = _synthetic_extract()
    frame = series_dependence(extract.panel, "examined", ("offshore_mwh",))
    assert set(frame["sample_role"]) == {"examined"}
    weekly = frame.loc[frame["lag_hours"] == 168].iloc[0]
    assert weekly["n_pairs"] == 0
    assert weekly["correlation"] is None or pd.isna(weekly["correlation"])
    assert set(frame["lag_hours"]) >= set(PHYSICAL_LAGS)


def test_all_seven_chapters_run_offline(tmp_path: Path) -> None:
    extract = _synthetic_extract()
    catalog = _catalog(extract)
    assert catalog["physical_hours"] == 216
    assert catalog["price_only_hours"] == 1
    assert set(extract.panel["sample_role"]) >= {"development", "validation", "examined"}
    assert {row["local_year"] for row in catalog["coverage_by_year"]} >= {2024, 2025, 2026}
    runners = (
        chapter_measurement,
        chapter_structure,
        chapter_residual,
        chapter_capture,
        chapter_coupling,
        chapter_prices,
        chapter_forecastability,
    )
    for runner in runners:
        runner(extract, tmp_path, catalog)

    autocorrelation = pd.read_csv(tmp_path / "tables" / "07_autocorrelation.csv")
    offshore = autocorrelation.loc[
        (autocorrelation["column"] == "offshore_mwh") & (autocorrelation["lag_hours"] != "ramp_1h")
    ]
    assert set(offshore["sample_role"]) == {"development", "validation", "examined"}
    keys = offshore.groupby(["sample_role", "column", "lag_hours"]).size()
    assert int(keys.max()) == 1
    weekly = offshore.loc[offshore["lag_hours"] == "168", "correlation"]
    assert weekly.isna().all()
    hourly = offshore.loc[offshore["lag_hours"] == "1", "correlation"]
    assert hourly.notna().all()
    assert len(hourly) == 3

    figure = tmp_path / "figures" / "07_offshore_persistence.png"
    image = plt.imread(figure)
    assert image.shape[0] > 200 and image.shape[1] > 400
    for name in (
        "01_coverage_by_year.csv",
        "02_ytd_energy.csv",
        "03_zone_price_bins.csv",
        "04_capture_by_year.csv",
        "05_exchange_availability.csv",
        "06_price_by_year.csv",
        "07_hierarchy_and_benchmarks.json",
    ):
        assert (tmp_path / "tables" / name).is_file()
