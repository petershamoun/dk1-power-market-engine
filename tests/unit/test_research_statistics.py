"""Lag pairs, price shape, bins, and quarter-hour spans."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd

from dk1_power.research.statistics import (
    binned_conditional_prices,
    correlation_at_exact_lags,
    negative_price_episodes,
    price_shape,
    standardised_skewness,
    within_hour_quarter_spans,
)


def _hours(start: datetime, count: int, step: int = 1) -> list[datetime]:
    return [start + timedelta(hours=step * index) for index in range(count)]


def test_exact_lag_does_not_bridge_a_missing_hour() -> None:
    start = datetime(2024, 6, 1, tzinfo=UTC)
    present = [start + timedelta(hours=hour) for hour in (0, 1, 2, 4, 5, 6)]
    values = [0.0, 1.0, 2.0, 10.0, 11.0, 12.0]
    rows = correlation_at_exact_lags(pd.Series(present), pd.Series(values), (1,))
    assert rows[0]["n_pairs"] == 4
    assert rows[0]["correlation"] == 1.0


def test_negative_episodes_split_on_gaps_zeros_and_missing_prices() -> None:
    start = datetime(2024, 6, 1, tzinfo=UTC)
    instants = [start + timedelta(hours=hour) for hour in (0, 1, 2, 3, 5)]
    prices = [-1.0, -2.0, 0.0, -3.0, -4.0]
    assert negative_price_episodes(pd.Series(instants), pd.Series(prices)) == [2, 1, 1]
    with_missing = pd.Series([-5.0, None, -6.0])
    missing_hours = _hours(start, 3)
    assert negative_price_episodes(pd.Series(missing_hours), with_missing) == [1, 1]


def test_price_shape_keeps_negative_prices_and_reports_no_test() -> None:
    shape = price_shape(pd.Series([-10.0, 0.0, 10.0]).to_numpy())
    assert shape["n"] == 3
    assert shape["mean"] == 0.0
    assert shape["share_negative"] == 1 / 3
    assert shape["minimum"] == -10.0
    assert standardised_skewness(pd.Series([-1.0, 0.0, 1.0]).to_numpy()) == 0.0


def test_thin_bins_are_counted_and_not_given_quantiles() -> None:
    residual = pd.Series([10.0] * 10 + [600.0] * 100)
    price = pd.Series(list(range(10)) + [50.0] * 100)
    table = binned_conditional_prices(residual, price, width=500.0, min_count=100)
    thin = table.loc[table["bin_left_mwh"] == 0.0].iloc[0]
    thick = table.loc[table["bin_left_mwh"] == 500.0].iloc[0]
    assert thin["n"] == 10
    assert not bool(thin["report_quantiles"])
    assert pd.isna(thin["p50"])
    assert thick["n"] == 100
    assert bool(thick["report_quantiles"])
    assert thick["p50"] == 50.0


def test_quarter_hour_span_requires_four_aligned_finite_prices() -> None:
    hour = datetime(2025, 10, 1, 22, tzinfo=UTC)
    instants = [hour + timedelta(minutes=minute) for minute in (0, 15, 30, 45)]
    prices = [10.0, 20.0, 30.0, 0.0]
    spans = within_hour_quarter_spans(instants, prices)
    assert bool(spans.iloc[0]["complete"])
    assert spans.iloc[0]["range_eur_mwh"] == 30.0
    assert spans.iloc[0]["mean_eur_mwh"] == 15.0
    duplicated = within_hour_quarter_spans(instants + [instants[0]], prices + [99.0])
    assert not bool(duplicated.iloc[0]["complete"])
    missing = within_hour_quarter_spans(instants[:3], prices[:3])
    assert not bool(missing.iloc[0]["complete"])
    assert missing.iloc[0]["mean_eur_mwh"] is None
