"""Accounting definitions for residual load, shares, and the candidate hierarchy."""

from __future__ import annotations

from datetime import date, timedelta

from dk1_power.data.timestamps import expected_utc_interval_starts
from dk1_power.research.definitions import (
    BIN_WIDTH_MWH,
    DISPATCHABLE_COLUMNS,
    bin_left_edge,
    coherent,
    expected_hour_count,
    hierarchy_proposals,
    price_distribution_permitted,
    reported_renewable_share,
    residual_loads,
    sample_role,
    sum_strict,
)

ADDENDS = (
    "central_power_mwh",
    "local_power_mwh",
    "commercial_power_mwh",
    "local_power_self_con_mwh",
    "offshore_wind_lt_100mw_mwh",
    "offshore_wind_ge_100mw_mwh",
    "onshore_wind_lt_50kw_mwh",
    "onshore_wind_ge_50kw_mwh",
    "hydro_power_mwh",
    "solar_power_lt_10kw_mwh",
    "solar_power_ge_10_lt_40kw_mwh",
    "solar_power_ge_40kw_mwh",
    "solar_power_self_con_mwh",
    "unknown_prod_mwh",
    "exchange_no_mwh",
    "exchange_se_mwh",
    "exchange_ge_mwh",
    "exchange_nl_mwh",
    "exchange_gb_mwh",
    "exchange_great_belt_mwh",
)


def _closed(**overrides: float | None) -> dict[str, float | None]:
    row: dict[str, float | None] = {
        "central_power_mwh": 100.0,
        "local_power_mwh": 50.0,
        "commercial_power_mwh": 20.0,
        "local_power_self_con_mwh": 5.0,
        "offshore_wind_lt_100mw_mwh": 10.0,
        "offshore_wind_ge_100mw_mwh": 30.0,
        "onshore_wind_lt_50kw_mwh": 1.0,
        "onshore_wind_ge_50kw_mwh": 40.0,
        "hydro_power_mwh": 2.0,
        "solar_power_lt_10kw_mwh": 3.0,
        "solar_power_ge_10_lt_40kw_mwh": 4.0,
        "solar_power_ge_40kw_mwh": 8.0,
        "solar_power_self_con_mwh": 1.5,
        "unknown_prod_mwh": 0.5,
        "exchange_no_mwh": 10.0,
        "exchange_se_mwh": -20.0,
        "exchange_ge_mwh": -15.0,
        "exchange_nl_mwh": 0.0,
        "exchange_gb_mwh": 6.0,
        "exchange_great_belt_mwh": -4.0,
    }
    row.update(overrides)
    row["gross_consumption_mwh"] = sum(value for name, value in row.items() if name in ADDENDS and value is not None)
    return row


def test_null_component_is_not_treated_as_zero() -> None:
    row = _closed()
    assert sum_strict(row, ("central_power_mwh", "local_power_mwh")) == 150.0
    row["local_power_mwh"] = None
    assert sum_strict(row, ("central_power_mwh", "local_power_mwh")) is None


def test_negative_solar_residual_is_retained() -> None:
    row = _closed(solar_power_self_con_mwh=-0.4)
    assert row["solar_power_self_con_mwh"] == -0.4
    domestic = residual_loads(row)["domestic"]
    dispatchable = sum_strict(row, DISPATCHABLE_COLUMNS)
    assert domestic.status == "defined"
    assert domestic.value_mwh is not None and dispatchable is not None
    assert abs(domestic.value_mwh - dispatchable) < 1e-9


def test_domestic_residual_matches_dispatchable_stack_when_identity_closes() -> None:
    row = _closed()
    domestic = residual_loads(row)["domestic"]
    dispatchable = sum_strict(row, DISPATCHABLE_COLUMNS)
    assert domestic.status == "defined"
    assert domestic.value_mwh is not None and dispatchable is not None
    assert abs(domestic.value_mwh - dispatchable) < 1e-9


def test_null_great_britain_exchange_is_an_omission_not_a_zero() -> None:
    row = _closed(exchange_gb_mwh=None)
    domestic = residual_loads(row)["domestic"]
    dispatchable = sum_strict(row, DISPATCHABLE_COLUMNS)
    assert domestic.status == "defined_with_exchange_omissions"
    assert domestic.missing == ("exchange_gb_mwh",)
    assert domestic.value_mwh is not None and dispatchable is not None
    assert abs(domestic.value_mwh - dispatchable) < 1e-9
    assert row["exchange_gb_mwh"] is None


def test_null_continuous_exchange_undefines_domestic_residual_only() -> None:
    row = _closed(exchange_no_mwh=None)
    loads = residual_loads(row)
    assert loads["domestic"].status == "undefined"
    assert loads["domestic"].value_mwh is None
    assert loads["zone"].value_mwh is not None
    assert loads["zone"].status == "defined"
    assert "exchange_no_mwh" not in loads["zone"].missing


def test_null_wind_undefines_every_residual() -> None:
    row = _closed(offshore_wind_ge_100mw_mwh=None)
    loads = residual_loads(row)
    assert all(item.status == "undefined" for item in loads.values())
    assert all(item.value_mwh is None for item in loads.values())


def test_renewable_share_requires_a_complete_denominator() -> None:
    complete = reported_renewable_share(_closed())
    assert complete is not None
    assert 0.0 < complete < 1.0
    assert reported_renewable_share(_closed(unknown_prod_mwh=None)) is None
    without_self = _closed(local_power_self_con_mwh=0.0, solar_power_self_con_mwh=0.0)
    assert reported_renewable_share(without_self) == reported_renewable_share(_closed())


def test_sample_roles_include_examined_2026_prices() -> None:
    assert sample_role(date(2019, 12, 31)) == "boundary"
    assert sample_role(date(2020, 1, 1)) == "development"
    assert sample_role(date(2024, 12, 31)) == "development"
    assert sample_role(date(2025, 1, 1)) == "validation"
    assert sample_role(date(2025, 12, 31)) == "validation"
    assert sample_role(date(2026, 1, 1)) == "examined"
    assert sample_role(date(2026, 11, 28)) == "examined"
    assert price_distribution_permitted("development")
    assert price_distribution_permitted("validation")
    assert price_distribution_permitted("examined")
    assert not price_distribution_permitted("boundary")


def test_expected_hours_follow_dst_and_the_leap_year() -> None:
    assert expected_hour_count(date(2024, 3, 31), date(2024, 4, 1)) == 23
    assert expected_hour_count(date(2024, 10, 27), date(2024, 10, 28)) == 25
    assert expected_hour_count(date(2020, 1, 1), date(2021, 1, 1)) == 8784
    assert len(expected_utc_interval_starts(date(2024, 3, 31), timedelta(hours=1))) == 23


def test_bin_edges_keep_negatives_and_zero() -> None:
    assert bin_left_edge(-0.1) == -BIN_WIDTH_MWH
    assert bin_left_edge(0.0) == 0.0
    assert bin_left_edge(BIN_WIDTH_MWH) == BIN_WIDTH_MWH
    assert bin_left_edge(-BIN_WIDTH_MWH) == -BIN_WIDTH_MWH


def test_hierarchy_does_not_claim_total_domestic_generation() -> None:
    proposals = {item.name: item for item in hierarchy_proposals()}
    assert proposals["settlement_wind"].supported
    assert proposals["settlement_renewables_excluding_self_consumption"].supported
    assert not proposals["total_domestic_generation"].supported
    assert "hydro" in proposals["settlement_renewables_excluding_self_consumption"].excluded
    bottoms = {"a": 1.0, "b": 2.0}
    assert coherent(bottoms, 3.0)
    assert not coherent(bottoms, 3.0 + 1e-4)


def test_gross_residual_keeps_self_consumption_and_trade() -> None:
    row = _closed()
    gross = residual_loads(row)["gross_based"]
    dispatchable = sum_strict(row, DISPATCHABLE_COLUMNS)
    exchanges = (
        row["exchange_no_mwh"]
        + row["exchange_se_mwh"]
        + row["exchange_ge_mwh"]
        + row["exchange_nl_mwh"]
        + row["exchange_gb_mwh"]
        + row["exchange_great_belt_mwh"]
    )
    assert gross.status == "defined"
    assert gross.value_mwh is not None and dispatchable is not None
    assert (
        abs(
            gross.value_mwh
            - (dispatchable + row["local_power_self_con_mwh"] + row["solar_power_self_con_mwh"] + exchanges)
        )
        < 1e-9
    )
