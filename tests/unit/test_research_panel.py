"""Hourly research panel: joins, reserved prices, and null handling."""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from dk1_power.research.panel import build_hourly_panel
from dk1_power.research.studies import complete_year_panel, exchange_series_by_year


def _settlement(hour: datetime, **overrides: float | None) -> dict[str, object]:
    row: dict[str, object] = {
        "hour_utc": hour,
        "price_area": "DK1",
        "central_power_mwh": 10.0,
        "local_power_mwh": 5.0,
        "commercial_power_mwh": 2.0,
        "local_power_self_con_mwh": 1.0,
        "offshore_wind_lt_100mw_mwh": 3.0,
        "offshore_wind_ge_100mw_mwh": 4.0,
        "onshore_wind_lt_50kw_mwh": 0.2,
        "onshore_wind_ge_50kw_mwh": 6.0,
        "hydro_power_mwh": 0.4,
        "solar_power_lt_10kw_mwh": 0.1,
        "solar_power_ge_10_lt_40kw_mwh": 0.2,
        "solar_power_ge_40kw_mwh": 0.3,
        "solar_power_self_con_mwh": 0.05,
        "unknown_prod_mwh": 0.01,
        "exchange_no_mwh": 1.0,
        "exchange_se_mwh": -1.0,
        "exchange_ge_mwh": -2.0,
        "exchange_nl_mwh": 0.0,
        "exchange_gb_mwh": 0.5,
        "exchange_great_belt_mwh": -0.4,
        "gross_consumption_mwh": 30.0,
        "derived_accounting_status": "closed",
        "derived_accounting_discrepancy_mwh": 0.0,
        "derived_solar_regime": "on_or_after_2020-01-01_observed_sample_boundary",
        "derived_self_consumption_regime": "published_before_observed_termination",
    }
    row.update(overrides)
    return row


def _price(hour: datetime, price: float, completeness: str = "complete") -> dict[str, object]:
    return {
        "hour_utc": hour,
        "price_area": "DK1",
        "price_eur": price,
        "completeness": completeness,
        "source_dataset": "Elspotprices",
        "original_resolution": "PT1H",
    }


def test_examined_2026_price_stays_in_the_descriptive_panel() -> None:
    development = datetime(2024, 6, 15, 10, tzinfo=UTC)
    examined = datetime(2025, 12, 31, 23, tzinfo=UTC)
    panel = build_hourly_panel(
        [_settlement(development), _settlement(examined)],
        [_price(development, 40.0), _price(examined, -12.5)],
    )
    by_hour = panel.set_index("hour_utc")
    assert by_hour.loc[development, "sample_role"] == "development"
    assert by_hour.loc[development, "price_eur"] == 40.0
    assert by_hour.loc[examined, "sample_role"] == "examined"
    assert by_hour.loc[examined, "descriptive_included"]
    assert by_hour.loc[examined, "price_eur"] == -12.5
    assert by_hour.loc[examined, "price_eur_stored"] == -12.5


def test_incomplete_price_is_not_filled() -> None:
    hour = datetime(2024, 1, 2, tzinfo=UTC)
    panel = build_hourly_panel([_settlement(hour)], [_price(hour, 10.0, completeness="incomplete")])
    assert panel.loc[0, "price_eur"] is None or panel["price_eur"].isna().all()
    assert panel.loc[0, "offshore_mwh"] == 7.0


def test_null_wind_component_does_not_become_zero() -> None:
    hour = datetime(2024, 1, 2, tzinfo=UTC)
    panel = build_hourly_panel(
        [_settlement(hour, offshore_wind_lt_100mw_mwh=None)],
        [],
    )
    assert panel.loc[0, "offshore_mwh"] is None or panel["offshore_mwh"].isna().all()
    assert panel.loc[0, "rl_domestic_status"] == "undefined"


def test_null_great_britain_does_not_drop_other_exchange_series() -> None:
    hour = datetime(2020, 2, 1, 12, tzinfo=UTC)
    panel = build_hourly_panel([_settlement(hour, exchange_gb_mwh=None)], [])
    table = exchange_series_by_year(panel, "development")
    norway = table.loc[table["column"] == "exchange_no_mwh"].iloc[0]
    britain = table.loc[table["column"] == "exchange_gb_mwh"].iloc[0]
    netherlands = table.loc[table["column"] == "exchange_nl_mwh"].iloc[0]
    assert norway["observed_hours"] == 1
    assert norway["import_share"] == 1.0
    assert britain["observed_hours"] == 0
    assert britain["null_hours"] == 1
    assert pd.isna(britain["import_share"])
    assert netherlands["exact_zero_share"] == 1.0
    assert panel.loc[0, "net_foreign_exchange_mwh"] is None or panel["net_foreign_exchange_mwh"].isna().all()


def test_incomplete_local_year_is_excluded_from_descriptive_panel() -> None:
    hour = datetime(2020, 6, 15, 10, tzinfo=UTC)
    panel = build_hourly_panel([_settlement(hour)], [])
    assert complete_year_panel(panel, "development").empty


def test_duplicate_settlement_hour_raises() -> None:
    hour = datetime(2024, 1, 2, tzinfo=UTC)
    with pytest.raises(ValueError, match="duplicate settlement"):
        build_hourly_panel([_settlement(hour), _settlement(hour)], [])
