"""Offline tests for cross-market alignment, availability and description.

Synthetic prices are not DK1 findings.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from cross_market.catalog import INFORMATION_SETS, level_name, spread_name
from cross_market.cli import main
from cross_market.empirical import MIN_ASSOCIATION_PAIRS, describe
from cross_market.experiment import common_evaluation_mask, model_frame
from cross_market.factors import fit_regional_factor
from cross_market.features import build_feature_frame
from cross_market.figures import write_figures
from cross_market.io import load_dk1_hours, load_neighbour_hours
from cross_market.topology import DOCUMENTED_DK1_LINK, ZONE_LINKS
from dk1_power.forecasting.origin import delivery_horizon
from dk1_power.forecasting.periods import SELECTION_START
from dk1_power.forecasting.prices import PUBLICATION_RULE_ID
from market_data.plan import NEIGHBOUR_ZONES


def test_feature_names_are_stable_and_sets_are_nested() -> None:
    assert level_name("DK2", "lag24h") == "nb_DK2_lag24h"
    assert spread_name("SE4", "lag48h") == "spread_SE4_minus_dk1_lag48h"
    assert INFORMATION_SETS["dk1_prices_calendar"] == ()
    levels = set(INFORMATION_SETS["dk1_plus_neighbour_prices"])
    spreads = set(INFORMATION_SETS["dk1_plus_neighbour_prices_and_spreads"])
    full = set(INFORMATION_SETS["dk1_plus_regional_factors"])
    assert levels < spreads < full
    assert "regional_pc1_lag24h" in full
    assert ZONE_LINKS["DK2"].status == DOCUMENTED_DK1_LINK
    assert ZONE_LINKS["SE4"].status != DOCUMENTED_DK1_LINK
    assert ZONE_LINKS["SE3"].status != DOCUMENTED_DK1_LINK


def test_target_day_price_is_not_a_predictor_and_nulls_stay_null() -> None:
    start = datetime(2020, 6, 13, tzinfo=UTC)
    dk1 = _hours(start, 72, lambda _stamp, _area: 4.0, "DK1")
    neighbours = _zones(start, 72, lambda _stamp, _area: 3.0)
    target = datetime(2020, 6, 15, 10, tzinfo=UTC)
    neighbours.loc[neighbours["delivery_time_utc"] == target, "price_eur"] = 500.0
    missing_at = datetime(2020, 6, 14, 12, tzinfo=UTC)
    neighbours.loc[
        (neighbours["delivery_time_utc"] == missing_at) & (neighbours["price_area"] == "NO2"),
        "price_eur",
    ] = None
    frame, _factor = build_feature_frame(dk1, neighbours, [date(2020, 6, 15)])
    row = frame.loc[frame["delivery_time_utc"] == target].iloc[0]
    assert row["publication_rule_id"] == PUBLICATION_RULE_ID
    assert row["nb_DK2_lag24h"] == 3.0
    assert row["spread_DK2_minus_dk1_lag24h"] == pytest.approx(-1.0)
    assert row["nb_DK2_lag24h_eligible_at"] <= row["origin_at_utc"]
    assert row["label_available_at_utc"] > row["origin_at_utc"]
    assert row["target_excluded_at_origin_reason"] == "future_vintage"
    leaked = frame.filter(like="nb_").select_dtypes(include="number")
    assert not (leaked == 500.0).any().any()
    gap_row = frame.loc[frame["delivery_time_utc"] == missing_at + timedelta(hours=24)].iloc[0]
    assert gap_row["nb_NO2_lag24h"] is None or pd.isna(gap_row["nb_NO2_lag24h"])
    assert gap_row["nb_NO2_lag24h"] != 0
    assert gap_row["spread_NO2_minus_dk1_lag24h"] is None or pd.isna(gap_row["spread_NO2_minus_dk1_lag24h"])
    matrix = model_frame(frame, "dk1_plus_neighbour_prices")
    assert "target_price_eur" not in matrix.columns
    assert list(matrix.columns) == list(INFORMATION_SETS["dk1_plus_neighbour_prices"])


def test_negative_prices_and_exact_utc_alignment() -> None:
    start = datetime(2020, 6, 13, tzinfo=UTC)
    dk1 = _hours(start, 72, lambda _stamp, _area: -2.5, "DK1")
    neighbours = _zones(start, 72, lambda _stamp, _area: -4.0)
    frame, _factor = build_feature_frame(dk1, neighbours, [date(2020, 6, 15)])
    row = frame.iloc[0]
    assert row["nb_DE_lag24h"] == -4.0
    assert row["neg_DE_lag24h"] == 1.0
    assert row["neg_DK1_lag24h"] == 1.0
    assert row["neg_count_lag24h"] == 6.0
    shifted = neighbours.copy()
    shifted["delivery_time_utc"] = shifted["delivery_time_utc"] + timedelta(minutes=15)
    missed, _factor = build_feature_frame(dk1, shifted, [date(2020, 6, 15)])
    assert missed["nb_DE_lag24h"].isna().all()
    naive = dk1.copy()
    naive["delivery_time_utc"] = naive["delivery_time_utc"].dt.tz_localize(None)
    with pytest.raises(ValueError, match="timezone-aware"):
        build_feature_frame(naive, neighbours, [date(2020, 6, 15)])


def test_autumn_last_hour_is_rejected_and_spring_lag_remains() -> None:
    autumn = date(2020, 10, 25)
    horizon = delivery_horizon(autumn)
    assert horizon.hour_count == 25
    last = horizon.hourly[-1]
    prices_start = datetime(2020, 10, 23, tzinfo=UTC)
    dk1 = _hours(prices_start, 96, lambda stamp, _area: 1.0 if stamp != last.delivery_time_utc else 8.0, "DK1")
    neighbours = _zones(
        prices_start,
        96,
        lambda stamp, area: 500.0 if stamp == last.delivery_time_utc and area == "DK2" else 4.0,
    )
    same_auction = last.delivery_time_utc - timedelta(hours=24)
    neighbours.loc[
        (neighbours["delivery_time_utc"] == same_auction) & (neighbours["price_area"] == "DK2"),
        "price_eur",
    ] = 9.0
    frame, _factor = build_feature_frame(dk1, neighbours, [autumn])
    assert len(frame) == 25
    assert frame["delivery_time_utc"].nunique() == 25
    last_row = frame.loc[frame["delivery_time_utc"] == last.delivery_time_utc].iloc[0]
    assert last_row["nb_DK2_lag24h_reason"] == "target_day_lag"
    assert pd.isna(last_row["nb_DK2_lag24h"])
    assert last_row["nb_DK2_prev_day"] == 4.0
    repeated = frame.loc[frame["local_hour"] == 2]
    assert len(repeated) == 2
    assert repeated["delivery_time_utc"].nunique() == 2

    spring = date(2020, 3, 29)
    spring_horizon = delivery_horizon(spring)
    assert spring_horizon.hour_count == 23
    spring_prices = _hours(datetime(2020, 3, 27, tzinfo=UTC), 96, lambda _stamp, _area: 6.0, "DK1")
    spring_neighbours = _zones(datetime(2020, 3, 27, tzinfo=UTC), 96, lambda _stamp, _area: 6.5)
    spring_frame, _factor = build_feature_frame(spring_prices, spring_neighbours, [spring])
    assert len(spring_frame) == 23
    assert (spring_frame["nb_SE3_lag24h_reason"] == "selected").all()
    assert (spring_frame["nb_SE3_lag24h"] == 6.5).all()


def test_factor_loadings_ignore_2025_and_2026() -> None:
    start = datetime(2019, 12, 30, tzinfo=UTC)
    dk1 = _hours(start, 24 * 6, lambda stamp, _area: 10.0 + stamp.hour, "DK1")
    neighbours = _zones(start, 24 * 6, lambda stamp, area: 10.0 + stamp.hour + (0 if area != "DE" else 1.0))
    early, fitted = build_feature_frame(dk1, neighbours, [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)])
    assert fitted.status == "fit"
    assert fitted.training_end_exclusive == SELECTION_START
    assert fitted.loadings is not None
    assert min(fitted.loadings) > 0
    later_start = datetime(2024, 12, 30, tzinfo=UTC)
    later_dk1 = pd.concat(
        [dk1, _hours(later_start, 24 * 4, lambda _stamp, _area: 10_000.0, "DK1")],
        ignore_index=True,
    )
    later_neighbours = pd.concat(
        [neighbours, _zones(later_start, 24 * 4, lambda _stamp, _area: -10_000.0)],
        ignore_index=True,
    )
    _later, refit = build_feature_frame(
        later_dk1,
        later_neighbours,
        [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3), date(2025, 1, 1)],
    )
    assert refit.loadings is not None
    assert np.allclose(refit.loadings, fitted.loadings)
    assert np.allclose(refit.mean_eur_mwh, fitted.mean_eur_mwh)
    with pytest.raises(ValueError, match="2025 and 2026"):
        fit_regional_factor(early, training_end=date(2025, 1, 1))
    scored = _later.loc[_later["delivery_local_date"] == date(2025, 1, 1), "regional_pc1_lag24h"]
    assert scored.notna().any()
    assert float(scored.abs().max()) > 10


def test_common_mask_uses_the_largest_set() -> None:
    start = datetime(2020, 1, 2, tzinfo=UTC)
    dk1 = _hours(start, 24 * 12, lambda stamp, _area: 20.0 + stamp.hour, "DK1")
    neighbours = _zones(start, 24 * 12, lambda stamp, _area: 18.0 + stamp.hour)
    holdout = datetime(2020, 1, 5, 5, tzinfo=UTC)
    neighbours.loc[
        (neighbours["delivery_time_utc"] == holdout) & (neighbours["price_area"] == "SE4"),
        "price_eur",
    ] = None
    frame, factor = build_feature_frame(dk1, neighbours, [date(2020, 1, 11), date(2020, 1, 12)])
    assert factor.status == "fit"
    mask = common_evaluation_mask(frame)
    blocked = frame.loc[frame["delivery_time_utc"] == datetime(2020, 1, 12, 5, tzinfo=UTC)]
    assert not bool(mask.loc[blocked.index].iloc[0])
    assert frame.loc[blocked.index, "nb_DK2_lag24h"].notna().all()
    assert int(mask.sum()) < len(frame)
    assert int(mask.sum()) > 0


def test_description_does_not_invent_an_empty_regime_and_respects_gaps() -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    stamps = [start + timedelta(hours=offset) for offset in range(80)]

    def price(stamp: datetime, area: str) -> float:
        index = stamps.index(stamp)
        if area == "DE":
            return math.sin((index - 2) / 3.0)
        return math.sin(index / 3.0)

    dk1 = _hours(start, 80, price, "DK1")
    neighbours = _zones(start, 80, price)
    dk1.loc[dk1["delivery_time_utc"] == stamps[40], "price_eur"] = None
    tables = describe(dk1, neighbours)
    overall = tables["correlation_overall"]
    dk2 = overall.loc[(overall["left_zone"] == "DK1") & (overall["right_zone"] == "DK2")].iloc[0]
    assert dk2["correlation"] == pytest.approx(1.0)
    assert dk2["pair_count"] >= MIN_ASSOCIATION_PAIRS
    crisis = tables["correlation_by_window"]
    year_2022 = crisis.loc[crisis["scope_value"] == "calendar_2022"]
    assert (year_2022["pair_count"] == 0).all()
    assert year_2022["correlation"].isna().all()
    lead = tables["lead_lag"]
    de = lead.loc[lead["price_area"] == "DE"]
    peak = int(de["association_peak_lag_hours"].iloc[0])
    assert peak == 2
    assert de.loc[de["lag_hours"] == 2, "correlation"].iloc[0] == pytest.approx(1.0)
    spreads = tables["spreads"].set_index("price_area")
    assert spreads.loc["DK2", "mean_eur_mwh"] == pytest.approx(0.0)
    assert spreads.loc["DK2", "interpretation"] == "descriptive_price_gap_not_capacity"


def test_figures_write_a_labelled_png(tmp_path: Path) -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    dk1 = _hours(start, 80, lambda stamp, _area: float(stamp.hour), "DK1")
    neighbours = _zones(start, 80, lambda stamp, area: float(stamp.hour) + (1 if area == "NO2" else 0))
    tables = describe(dk1, neighbours)
    paths = write_figures(tables, tmp_path, source_note="Synthetic fixture. Not a DK1 finding.")
    assert paths
    assert paths[0].read_bytes().startswith(b"\x89PNG")


def test_missing_database_exits_without_a_finding(tmp_path: Path) -> None:
    output = tmp_path / "out"
    status = main(
        [
            "empirical",
            "--dk1",
            str(tmp_path / "dk1.duckdb"),
            "--neighbours",
            str(tmp_path / "neighbour_prices.duckdb"),
            "--output",
            str(output),
        ]
    )
    assert status == 2
    assert not output.exists()
    with pytest.raises(ValueError, match="DK1 warehouse"):
        load_neighbour_hours(tmp_path / "dk1.duckdb")


def test_reader_returns_stored_eur_prices(tmp_path: Path) -> None:
    dk1_path = tmp_path / "prices.duckdb"
    neighbour_path = tmp_path / "neighbour_prices.duckdb"
    stamp = datetime(2020, 1, 1, 23, tzinfo=UTC)
    _store_price(dk1_path, "price_hour_eur", stamp, "DK1", 12.5)
    _store_price(neighbour_path, "neighbour_hour_eur", stamp, "SE3", -6.0)
    dk1 = load_dk1_hours(dk1_path)
    neighbours = load_neighbour_hours(neighbour_path)
    assert dk1.iloc[0]["price_eur"] == 12.5
    assert neighbours.iloc[0]["price_eur"] == -6.0
    assert neighbours.iloc[0]["price_area"] == "SE3"


def _hours(start: datetime, count: int, price_at, area: str) -> pd.DataFrame:
    rows = []
    for offset in range(count):
        stamp = start + timedelta(hours=offset)
        price = price_at(stamp, area)
        rows.append(
            {
                "delivery_time_utc": stamp,
                "price_area": area,
                "price_eur": price,
                "completeness": "complete" if price is not None else "incomplete",
                "unit": "EUR/MWh",
            }
        )
    return pd.DataFrame(rows)


def _zones(start: datetime, count: int, price_at) -> pd.DataFrame:
    return pd.concat([_hours(start, count, price_at, zone) for zone in NEIGHBOUR_ZONES], ignore_index=True)


def _store_price(path: Path, table: str, stamp: datetime, area: str, price: float) -> None:
    connection = duckdb.connect(str(path))
    connection.execute(
        f"""
        CREATE TABLE {table} (
            delivery_time_utc TIMESTAMPTZ,
            price_area VARCHAR,
            price_eur DOUBLE,
            completeness VARCHAR,
            original_resolution VARCHAR,
            built_at TIMESTAMPTZ
        )
        """
    )
    connection.execute(
        f"INSERT INTO {table} VALUES (?, ?, ?, 'complete', 'PT1H', ?)",
        [stamp, area, price, stamp],
    )
    connection.close()
