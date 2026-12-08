"""Final Phase 2A definitions. Fixtures are synthetic. They are not DK1 history."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pandas as pd

from dk1_power.research.capture import capture_metrics
from dk1_power.research.definitions import (
    RENEWABLE_COLUMNS,
    coherent,
    renewable_hierarchy_nodes,
    residual_loads,
    sum_strict,
)
from dk1_power.research.panel import build_hourly_panel, build_price_panel
from dk1_power.research.samples import (
    common_ytd_cutoff,
    figure_caption,
    fill_year_span,
    in_common_ytd,
    missing_delivery_hours,
    year_coverage,
    ytd_end_exclusive,
)
from dk1_power.research.statistics import negative_price_episodes, within_hour_quarter_spans
from tests.unit.test_research_definitions import _closed
from tests.unit.test_research_panel import _price, _settlement


def test_zone_residual_does_not_subtract_exchange() -> None:
    row = _closed()
    zone = residual_loads(row)["zone"].value_mwh
    domestic = residual_loads(row)["domestic"].value_mwh
    held = dict(row)
    held["exchange_gb_mwh"] = 40.0
    assert residual_loads(held)["zone"].value_mwh == zone
    assert residual_loads(held)["domestic"].value_mwh != domestic
    consistent = _closed(exchange_gb_mwh=40.0)
    delta = 40.0 - float(row["exchange_gb_mwh"])
    moved = residual_loads(consistent)["zone"].value_mwh
    assert zone is not None and moved is not None
    assert abs(moved - (zone + delta)) < 1e-9


def test_null_self_consumption_is_not_zero_and_is_not_spliced() -> None:
    row = _closed(local_power_self_con_mwh=None)
    loads = residual_loads(row)
    assert loads["zone"].status == "undefined"
    assert loads["zone"].value_mwh is None
    assert loads["domestic"].value_mwh is None
    assert loads["gross_based"].status == "defined"
    assert loads["gross_based"].value_mwh is not None
    wind = sum_strict(
        row,
        (
            "offshore_wind_lt_100mw_mwh",
            "offshore_wind_ge_100mw_mwh",
            "onshore_wind_lt_50kw_mwh",
            "onshore_wind_ge_50kw_mwh",
        ),
    )
    solar = sum_strict(row, ("solar_power_lt_10kw_mwh", "solar_power_ge_10_lt_40kw_mwh", "solar_power_ge_40kw_mwh"))
    assert wind is not None and solar is not None
    assert abs(loads["gross_based"].value_mwh - (row["gross_consumption_mwh"] - wind - solar)) < 1e-9


def test_partial_year_and_common_year_to_date_window() -> None:
    coverage = year_coverage(2026, 100)
    assert coverage["calendar_label"] == "partial_year"
    assert coverage["annualised"] is False
    assert coverage["expected_hours"] > coverage["observed_hours"]
    cutoff = date(2026, 11, 28)
    assert common_ytd_cutoff([date(2020, 6, 1), cutoff]) == cutoff
    assert in_common_ytd(date(2020, 11, 28), cutoff)
    assert not in_common_ytd(date(2020, 11, 29), cutoff)
    assert ytd_end_exclusive(2020, cutoff) == date(2020, 11, 29)
    leap_cutoff = date(2024, 2, 29)
    assert ytd_end_exclusive(2023, leap_cutoff) == date(2023, 3, 1)
    assert in_common_ytd(date(2023, 2, 28), leap_cutoff)
    assert in_common_ytd(date(2024, 2, 29), leap_cutoff)
    filled = fill_year_span([year_coverage(2020, 8784), year_coverage(2022, 10)])
    assert [row["local_year"] for row in filled] == [2020, 2021, 2022]
    assert filled[1]["observed_hours"] == 0
    assert filled[1]["annualised"] is False


def test_missing_timestamp_keeps_its_clock_position() -> None:
    start = datetime(2024, 6, 1, tzinfo=UTC)
    observed = [start, start + timedelta(hours=2)]
    missing = missing_delivery_hours(observed, [(date(2024, 6, 1), date(2024, 6, 2))])
    gap = missing.loc[missing["location"] == "interior_gap"]
    assert len(gap) == 1
    assert "2024-06-01T01:00:00" in str(gap.iloc[0]["hour_utc"])
    assert gap.iloc[0]["interpretation"] == "unclassified_absence"


def test_capture_price_uses_the_matched_timestamps() -> None:
    result = capture_metrics([10.0, None, 30.0], [1.0, 5.0, 1.0])
    assert result.status == "defined"
    assert result.capture_price_eur_mwh == 20.0
    assert result.reference_price_eur_mwh == 20.0
    assert result.generation_mwh == 2.0
    assert result.excluded_null_hours == 1
    zero = capture_metrics([10.0, 30.0], [0.0, 2.0])
    assert zero.capture_price_eur_mwh == 30.0
    assert zero.reference_price_eur_mwh == 20.0
    assert zero.zero_generation_hours == 1
    refused = capture_metrics([10.0, 40.0], [-2.0, 4.0])
    assert refused.capture_price_eur_mwh == 40.0
    assert refused.reference_price_eur_mwh == 40.0
    assert refused.excluded_negative_mwh == -2.0
    assert refused.excluded_negative_hours == 1


def test_zero_and_negative_capture_denominators_are_not_reported_as_rates() -> None:
    zeros = capture_metrics([10.0, 12.0], [0.0, 0.0])
    assert zeros.status == "zero_or_invalid_denominator"
    assert zeros.capture_price_eur_mwh is None
    assert zeros.capture_rate is None
    negative_reference = capture_metrics([-2.0, -4.0], [1.0, 1.0])
    assert negative_reference.capture_price_eur_mwh == -3.0
    assert negative_reference.capture_spread_eur_mwh == 0.0
    assert negative_reference.capture_rate is None
    assert negative_reference.capture_rate_meaningful is False


def test_negative_price_exposure_uses_generation_weights() -> None:
    result = capture_metrics([-5.0, 10.0], [4.0, 1.0])
    assert result.negative_price_generation_mwh == 4.0
    assert result.negative_price_generation_share == 0.8


def test_quarter_step_episodes_do_not_bridge_a_gap() -> None:
    start = datetime(2025, 10, 1, 22, tzinfo=UTC)
    instants = [start + timedelta(minutes=minute) for minute in (0, 15, 45)]
    assert negative_price_episodes(pd.Series(instants), pd.Series([-1.0, -2.0, -3.0]), step=timedelta(minutes=15)) == [
        2,
        1,
    ]


def test_quarter_hour_mean_is_not_the_extreme() -> None:
    hour = datetime(2025, 10, 1, 22, tzinfo=UTC)
    instants = [hour + timedelta(minutes=minute) for minute in (0, 15, 30, 45)]
    spans = within_hour_quarter_spans(instants, [10.0, 20.0, 30.0, 400.0])
    assert spans.iloc[0]["mean_eur_mwh"] == 115.0
    assert spans.iloc[0]["maximum_eur_mwh"] == 400.0
    assert spans.iloc[0]["range_eur_mwh"] == 390.0


def test_renewable_hierarchy_has_eleven_nodes_and_is_not_domestic_generation() -> None:
    nodes = renewable_hierarchy_nodes()
    assert len(nodes) == 11
    assert sum(node.level == "bottom" for node in nodes) == 7
    assert nodes[-1].name == "renewable"
    bottoms = {column: float(index + 1) for index, column in enumerate(RENEWABLE_COLUMNS)}
    assert coherent(bottoms, float(sum(bottoms.values())))
    assert not any(node.name == "total_domestic_generation" for node in nodes)


def test_price_only_hours_survive_beside_the_settlement_panel() -> None:
    settled = datetime(2024, 6, 15, 10, tzinfo=UTC)
    price_only = datetime(2026, 3, 1, 12, tzinfo=UTC)
    physical = build_hourly_panel([_settlement(settled)], [_price(settled, 20.0), _price(price_only, -8.0)])
    prices = build_price_panel([_price(settled, 20.0), _price(price_only, -8.0)])
    assert len(physical) == 1
    assert len(prices) == 2
    examined = prices.loc[prices["sample_role"] == "examined"].iloc[0]
    assert examined["price_eur"] == -8.0
    assert bool(examined["descriptive_included"])


def test_caption_uses_the_supplied_sample_rather_than_a_fixed_phrase() -> None:
    caption = figure_caption(
        title="Zone residual demand",
        quantity="Matched hours",
        start="2026-01-01",
        end="2026-08-31",
        observations=12,
        unit="hours",
        source="Energinet settlement and day-ahead prices, DK1",
        note="Hours with a defined zone residual and a hourly price.",
    )
    assert "2026-01-01" in caption
    assert "2026-08-31" in caption
    assert "n=12" in caption
    assert "Energinet settlement and day-ahead prices" in caption
    assert "not annualised" not in caption
    assert "January–June 2020" not in caption
