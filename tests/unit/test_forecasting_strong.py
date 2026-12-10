"""Offline tests for the LEAR and elastic-net benchmarks."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd

from dk1_power.forecasting.benchmark import selection_history
from dk1_power.forecasting.dm import diebold_mariano, paired_daily_mae, retrospective_dm_tests
from dk1_power.forecasting.features import (
    LEAR_PROFILE_COLUMNS,
    WEEKDAY_COLUMNS,
    ExogenousColumn,
    ForecastFeatureSet,
    attach_lear_profiles,
    dst_profile_report,
    lear_profile_column,
    mask_unavailable_exogenous,
)
from dk1_power.forecasting.harness import eligible_training_rows, walk_forward
from dk1_power.forecasting.lear import ElasticNetAutoregression, LassoEstimatedAutoregression
from dk1_power.forecasting.models import PersistenceWithErrorQuantiles, RidgeAutoregression, TrainingBatch
from dk1_power.forecasting.origin import delivery_horizon
from dk1_power.forecasting.penalised import FitCache, fit_penalised
from dk1_power.forecasting.prices import PriceBook, build_feature_frame
from dk1_power.forecasting.ridge_compare import RIDGE_HOURLY, RIDGE_POOLED, RestrictedRidge
from dk1_power.forecasting.selection import ForecastCandidate, choose_on_common_sample
from dk1_power.forecasting.strong_benchmark import (
    run_strong_price_benchmark,
    select_lear_specification,
    smoke_plan,
)
from dk1_power.forecasting.transforms import fit_asinh, fit_transform


def test_asinh_roundtrip_keeps_a_negative_price() -> None:
    sample = np.array([-40.0, -5.0, 0.0, 10.0, 80.0])
    transform = fit_asinh(sample)
    assert transform.name == "asinh"
    recovered = transform.invert(transform.apply(sample))
    np.testing.assert_allclose(recovered, sample)
    assert transform.apply(np.array([-40.0]))[0] < 0.0


def test_asinh_scale_uses_only_the_prices_it_is_given() -> None:
    training = np.array([10.0, 12.0, 11.0, 9.0, -3.0])
    without_spike = fit_asinh(training)
    with_spike = fit_asinh(np.concatenate([training, [10_000.0]]))
    assert without_spike.location != with_spike.location or without_spike.scale != with_spike.scale
    held_out = fit_asinh(training)
    assert held_out.location == without_spike.location
    assert held_out.scale == without_spike.scale
    assert fit_transform("identity", training).apply(np.array([-7.0]))[0] == -7.0


def test_lear_profile_has_the_canonical_96_price_columns_and_dst_holes() -> None:
    assert len(LEAR_PROFILE_COLUMNS) == 96
    assert lear_profile_column(1, 2) == "lear_d1_h02"
    spring_eve = date(2026, 3, 28)
    spring = date(2026, 3, 29)
    after_spring = date(2026, 3, 30)
    autumn = date(2026, 10, 25)
    frame = _prices(spring_eve, after_spring + timedelta(days=1), price=15.0)
    autumn_frame = _prices(date(2026, 10, 18), date(2026, 10, 26), price=15.0)
    built = attach_lear_profiles(
        build_feature_frame(PriceBook.from_frame(frame), [after_spring]),
        PriceBook.from_frame(frame),
    )
    assert built["lear_d1_h02"].isna().all()
    assert not (built["lear_d1_h02"] == 0).any()
    assert built["lear_d1_h03"].notna().all()
    autumn_hours = delivery_horizon(autumn).hour_count
    spring_hours = delivery_horizon(spring).hour_count
    assert autumn_hours == 25
    assert spring_hours == 23
    autumn_built = attach_lear_profiles(
        build_feature_frame(PriceBook.from_frame(autumn_frame), [autumn]),
        PriceBook.from_frame(autumn_frame),
    )
    repeated = autumn_built.loc[autumn_built["local_hour"] == 2]
    assert list(repeated["local_hour_occurrence"]) == [1, 2]
    assert repeated["delivery_time_utc"].nunique() == 2
    assert repeated["lear_d1_h02"].notna().all()


def test_exogenous_values_after_the_origin_are_masked() -> None:
    origin = datetime(2024, 6, 1, 9, 0, tzinfo=UTC)
    later = origin + timedelta(hours=2)
    frame = pd.DataFrame({"origin_at_utc": [origin, origin]})
    column = ExogenousColumn(
        name="neighbour_price",
        values=pd.Series([30.0, 90.0]),
        available_at_utc=pd.Series([origin - timedelta(hours=1), later]),
    )
    masked = mask_unavailable_exogenous(frame, [column])
    assert masked.loc[0, "neighbour_price"] == 30.0
    assert pd.isna(masked.loc[1, "neighbour_price"])


def test_penalty_standardises_on_the_supplied_rows_only() -> None:
    rng = np.random.default_rng(0)
    rows = np.column_stack([np.linspace(-2.0, 2.0, 40), rng.normal(size=40)])
    target = 3.0 * rows[:, 0]
    fitted = fit_penalised(rows, target, alphas=(1e-4, 1e-2, 1.0), l1_ratio=1.0)
    np.testing.assert_allclose(fitted.column_center, rows.mean(axis=0))
    assert abs(fitted.coef[0]) > abs(fitted.coef[1])
    longer = np.vstack([rows, [[500.0, 500.0]]])
    refit = fit_penalised(longer, np.concatenate([target, [0.0]]), alphas=(1e-4,), l1_ratio=1.0)
    assert not np.allclose(refit.column_center, fitted.column_center)


def test_repeated_autumn_hour_keeps_its_own_level() -> None:
    early = _prices(date(2024, 10, 27), date(2024, 10, 28), price_for=_autumn_price)
    late = _prices(date(2025, 9, 1), date(2025, 10, 27), price_for=_autumn_price)
    prices = pd.concat([early, late], ignore_index=True)
    book = PriceBook.from_frame(prices)
    target = date(2025, 10, 26)
    days = [date(2024, 10, 27), *_days(date(2025, 9, 1), date(2025, 10, 27))]
    features = attach_lear_profiles(build_feature_frame(book, days), book)
    model = LassoEstimatedAutoregression(min_rows=10, alphas=(1e-4, 1.0), hours=(2,))
    origin = features.loc[features["delivery_local_date"] == target, "origin_at_utc"].iloc[0]
    model.fit(TrainingBatch(features=features, refit_origin_at_utc=origin, label_availability_cutoff_utc=origin))
    assert model._adjustment_n == 1
    assert model._adjustment == 6.0
    day = features.loc[features["delivery_local_date"] == target].copy()
    issued = model.predict(day.drop(columns=["target_price_eur", "label_available_at_utc"]))
    points = issued.point.to_numpy(dtype=float)
    hour = day["local_hour"].to_numpy(dtype=int)
    occurrence = day["local_hour_occurrence"].to_numpy(dtype=int)
    first = points[(hour == 2) & (occurrence == 1)]
    second = points[(hour == 2) & (occurrence == 2)]
    assert first.size == 1 and second.size == 1
    assert np.isfinite(first[0]) and np.isfinite(second[0])
    assert second[0] - first[0] == 6.0


def test_future_prices_do_not_change_an_earlier_lear_forecast() -> None:
    frame = _prices(date(2024, 1, 1), date(2024, 2, 5), price=12.0)
    early = _lear_points(frame)
    mutated = frame.copy()
    mutated.loc[mutated.index[-1], "price_eur"] = -250.0
    revised = _lear_points(mutated)
    pd.testing.assert_series_equal(early, revised)


def test_selection_ignores_a_2025_price_spike() -> None:
    base = _prices(date(2023, 12, 15), date(2024, 1, 20), price=18.0)
    spiked = base.copy()
    extra = _prices(date(2025, 1, 5), date(2025, 1, 6), price=4000.0)
    spiked = pd.concat([spiked, extra], ignore_index=True)
    kwargs = {
        "transforms": ("identity", "asinh"),
        "windows": (("expanding", None),),
        "min_rows": 8,
        "alphas": (1.0,),
        "hours": (0,),
    }
    calm = select_lear_specification(_feature_frame(base), **kwargs)
    shocked = select_lear_specification(_feature_frame(spiked), **kwargs)
    assert calm["chosen_transform"] == shocked["chosen_transform"]
    assert calm["chosen_window"] == shocked["chosen_window"]
    assert calm["frozen_before_pseudo_out_of_sample"] is True
    assert "p_value" not in calm


def test_daily_loss_and_diebold_mariano() -> None:
    rows = []
    day = date(2024, 5, 1)
    for hour in range(4):
        delivery = datetime(2024, 5, 1, hour, tzinfo=UTC)
        for model, point in (("LEAR", 1.0), ("P1", 3.0)):
            rows.append(
                {
                    "model_id": model,
                    "delivery_time_utc": delivery,
                    "delivery_local_date": day,
                    "target_price_eur": 0.0,
                    "point": point,
                }
            )
    daily = paired_daily_mae(pd.DataFrame(rows), "LEAR", "P1")
    assert daily.loc[0, "mae_a"] == 1.0
    assert daily.loc[0, "mae_b"] == 3.0
    result = diebold_mariano(np.full(12, 1.0), np.full(12, 3.0))
    assert result["mean_loss_differential"] == -2.0
    assert result["p_value"] == 0.0


def test_persistence_points_are_unchanged_by_lear_columns() -> None:
    prices = _prices(date(2024, 4, 1), date(2024, 4, 12), price=-2.0)
    book = PriceBook.from_frame(prices)
    base = build_feature_frame(book, _days(date(2024, 4, 2), date(2024, 4, 12)))
    extended = attach_lear_profiles(base, book)
    plain = walk_forward(base, PersistenceWithErrorQuantiles)
    with_lear = walk_forward(extended, PersistenceWithErrorQuantiles)
    pd.testing.assert_series_equal(plain["point"], with_lear["point"])


def test_elastic_net_rejects_a_pure_lasso_weight() -> None:
    try:
        ElasticNetAutoregression(l1_ratio=1.0)
    except ValueError as exc:
        assert "between" in str(exc)
    else:
        raise AssertionError("an elastic net with an L1 weight of 1 is a LEAR")


def test_end_to_end_strong_benchmark_is_not_a_dk1_finding(tmp_path) -> None:
    prices = _prices(date(2023, 12, 15), date(2024, 1, 25), price=22.0)
    prices.loc[10, "price_eur"] = -6.0
    manifest = run_strong_price_benchmark(
        prices,
        tmp_path,
        empirical_dk1_results=False,
        transforms=("identity",),
        windows=(("expanding", None),),
        l1_ratios=(0.5,),
        min_rows=8,
        alphas=(1.0,),
        hours=(0,),
        ridge_alphas=(1.0,),
    )
    assert manifest["empirical_dk1_results"] is False
    assert manifest["scores_are_dk1_findings"] is False
    assert manifest["p0_p1_p2_unchanged"] is True
    assert manifest["dm_used_for_selection"] is False
    assert manifest["lear_transform"] == "identity"
    assert manifest["canonical_estimator"] == "lasso_lars_aic"
    assert manifest["implemented_estimator"] == "sklearn_lasso_lars_ic"
    assert manifest["elastic_net_estimator"] == "sklearn_coordinate_descent_aic"
    assert manifest["dm_used_for_selection"] is False
    assert manifest["p2_selection"] == "own_sample_mae_on_2024"
    assert manifest["smoke_run"] is False
    selection = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert selection["lear"]["own_sample_mae_used_for_selection"] is False
    predictions = pd.read_parquet(tmp_path / "predictions.parquet")
    assert set(predictions["model_id"]) == {"P0", "P1", "P2", "RIDGE-P", "RIDGE-H", "LEAR", "EN"}
    point_models = ["LEAR", "EN", "P2", "RIDGE-P", "RIDGE-H"]
    assert not predictions.loc[predictions["model_id"].isin(point_models), "q10"].notna().any()
    assert predictions["target_price_eur"].min() < 0
    common = pd.read_csv(tmp_path / "evaluation.csv")
    matched = common.loc[(common["sample"] == "common") & (common["slice"] == "all")]
    assert matched["n"].nunique() == 1
    assert (tmp_path / "dm_tests.csv").exists()
    assert (tmp_path / "daily_mae.csv").exists()


def _lear_points(prices: pd.DataFrame) -> pd.Series:
    features = _feature_frame(prices)
    predictions = walk_forward(
        features,
        lambda: LassoEstimatedAutoregression(min_rows=8, alphas=(1.0,), hours=(0,)),
        refit="daily",
    )
    early = predictions["origin_at_utc"].min()
    return predictions.loc[predictions["origin_at_utc"] == early, "point"].reset_index(drop=True)


def _feature_frame(prices: pd.DataFrame) -> pd.DataFrame:
    book = PriceBook.from_frame(prices)
    days = sorted({delivery_horizon_day(stamp) for stamp in prices["delivery_time_utc"]})
    return attach_lear_profiles(build_feature_frame(book, days), book)


def delivery_horizon_day(value: object) -> date:
    from dk1_power.data.timestamps import wall_time_in_copenhagen

    stamp = pd.Timestamp(value)
    return wall_time_in_copenhagen(stamp.to_pydatetime()).date()


def _days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor < end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _autumn_price(local_hour: int, occurrence: int) -> float:
    return 20.0 + local_hour + (6.0 if local_hour == 2 and occurrence == 2 else 0.0)


def test_weekday_dummies_use_sunday_as_the_baseline() -> None:
    prices = _prices(date(2024, 1, 14), date(2024, 1, 16), price=10.0)
    book = PriceBook.from_frame(prices)
    built = attach_lear_profiles(build_feature_frame(book, [date(2024, 1, 14), date(2024, 1, 15)]), book)
    sunday = built.loc[built["delivery_local_date"] == date(2024, 1, 14), list(WEEKDAY_COLUMNS)]
    monday = built.loc[built["delivery_local_date"] == date(2024, 1, 15), list(WEEKDAY_COLUMNS)]
    assert set(sunday.to_numpy().ravel()) == {0.0}
    assert monday["lear_wd_mon"].iloc[0] == 1.0
    assert monday.drop(columns=["lear_wd_mon"]).to_numpy().sum() == 0.0
    names = ForecastFeatureSet().design_columns()
    assert names[: len(LEAR_PROFILE_COLUMNS)] == LEAR_PROFILE_COLUMNS
    assert WEEKDAY_COLUMNS == names[len(LEAR_PROFILE_COLUMNS) : len(LEAR_PROFILE_COLUMNS) + 6]


def test_dst_profile_loss_is_counted_separately() -> None:
    prices = _prices(date(2026, 3, 20), date(2026, 3, 31), price=12.0)
    book = PriceBook.from_frame(prices)
    built = attach_lear_profiles(build_feature_frame(book, [date(2026, 3, 30)]), book)
    report = dst_profile_report(built)
    assert report["rows"] == 24
    assert report["rows_blocked_only_by_dst_profile"] == 24
    assert built["lear_d1_h02"].isna().all()


def test_common_sample_does_not_reward_a_model_that_skips_hours() -> None:
    easy = [_stamp(hour) for hour in range(2)]
    hard = [_stamp(hour) for hour in range(2, 4)]
    population = pd.Series(easy + hard)
    careful = _candidate_frame(easy + hard, point=10.0, target=[0.0, 0.0, 100.0, 100.0])
    skipper = _candidate_frame(easy, point=0.0, target=[0.0, 0.0])
    decision = choose_on_common_sample(
        [
            ForecastCandidate("skipper", skipper, ()),
            ForecastCandidate("careful", careful, ()),
        ],
        population,
        selection_start=date(2024, 1, 1),
        selection_end=date(2025, 1, 1),
    )
    assert decision["chosen_key"] == "careful"
    by_key = {row["key"]: row for row in decision["candidates"]}
    assert by_key["skipper"]["own_sample_mae"] < by_key["careful"]["own_sample_mae"]
    assert by_key["skipper"]["eligible_for_selection"] is False
    assert decision["own_sample_mae_used_for_selection"] is False


def test_diebold_mariano_uses_calendar_gaps_and_retrospective_windows() -> None:
    losses = np.array([1.0, 0.0, 1.0])
    consecutive_dates = [date(2024, 1, day) for day in (1, 2, 3)]
    consecutive = diebold_mariano(losses, np.zeros(3), dates=consecutive_dates)
    spaced = diebold_mariano(
        losses,
        np.zeros(3),
        hac_lag=7,
        dates=[date(2024, 1, 1), date(2024, 1, 2), date(2024, 2, 1)],
    )
    assert consecutive["dm"] != spaced["dm"]
    assert spaced["n_calendar_gaps"] > 0
    adjacent = diebold_mariano(np.full(12, 1.0), np.full(12, 3.0))
    assert adjacent["p_value"] == 0.0
    assert adjacent["reference_distribution"] == "student_t"
    rows = []
    for year, month, count in ((2024, 6, 4), (2025, 3, 4), (2026, 8, 4)):
        for day in range(1, count + 1):
            delivery = datetime(year, month, day, tzinfo=UTC)
            for model, point in (("LEAR", 1.0), ("P1", 4.0), ("RIDGE-H", 2.0)):
                rows.append(
                    {
                        "model_id": model,
                        "delivery_time_utc": delivery,
                        "delivery_local_date": date(year, month, day),
                        "target_price_eur": 0.0,
                        "point": point,
                    }
                )
    table = retrospective_dm_tests(
        pd.DataFrame(rows),
        (("LEAR", "P1"), ("LEAR", "RIDGE-H")),
        windows=(
            ("2025", date(2025, 1, 1), date(2026, 1, 1), "retrospective_pseudo_out_of_sample"),
            ("2026", date(2026, 1, 1), date(2027, 1, 1), "retrospective_stress"),
            ("2025_2026", date(2025, 1, 1), date(2027, 1, 1), "retrospective_combined"),
        ),
    )
    assert set(table["evaluation_window"]) == {"2025", "2026", "2025_2026"}
    combined = table.loc[(table["evaluation_window"] == "2025_2026") & (table["hac_lag"] == 7)]
    assert set(combined["n_days"]) == {8}
    assert not table["used_for_selection"].any()
    assert set(table["hac_lag"]) == {0, 7, 14, 28}
    primary = table.loc[table["primary_hac"]]
    assert set(primary["hac_lag"]) == {7}


def test_pooled_ridge_predictions_differ_across_delivery_hours() -> None:
    frame = _flat_design_frame()
    origin = frame["origin_at_utc"].iloc[-1]
    batch = TrainingBatch(features=frame, refit_origin_at_utc=origin, label_availability_cutoff_utc=origin)
    pooled = RestrictedRidge(1.0, architecture=RIDGE_POOLED, hours=(0, 1), min_rows=10)
    hourly = RestrictedRidge(1.0, architecture=RIDGE_HOURLY, hours=(0, 1), min_rows=10)
    shrunk = RestrictedRidge(1.0e6, architecture=RIDGE_POOLED, hours=(0, 1), min_rows=10)
    pooled.fit(batch)
    hourly.fit(batch)
    shrunk.fit(batch)
    assert pooled.feature_names == hourly.feature_names
    predict = frame.drop(columns=["target_price_eur", "label_available_at_utc"])
    pooled_point = pooled.predict(predict).point.to_numpy()
    hourly_point = hourly.predict(predict).point.to_numpy()
    shrunk_point = shrunk.predict(predict).point.to_numpy()
    hours = frame["local_hour"].to_numpy()
    pooled_hour_0 = float(np.nanmean(pooled_point[hours == 0]))
    pooled_hour_1 = float(np.nanmean(pooled_point[hours == 1]))
    assert abs(pooled_hour_0 - pooled_hour_1) > 5.0
    assert abs(pooled_hour_0) < 1.0
    assert abs(pooled_hour_1 - 20.0) < 1.0
    assert abs(float(np.nanmean(hourly_point[hours == 0]))) < 1.0
    assert abs(float(np.nanmean(hourly_point[hours == 1])) - 20.0) < 1.0
    assert abs(float(np.nanmean(shrunk_point[hours == 0]))) < 1.0
    assert abs(float(np.nanmean(shrunk_point[hours == 1])) - 20.0) < 1.0


def test_pooled_ridge_shares_slopes_across_hours() -> None:
    frame = _flat_design_frame()
    signal = np.linspace(-2.0, 2.0, frame["delivery_local_date"].nunique())
    by_day = {day: value for day, value in zip(sorted(frame["delivery_local_date"].unique()), signal, strict=True)}
    column = "lear_d1_h00"
    frame[column] = frame["delivery_local_date"].map(by_day).astype(float)
    hour = frame["local_hour"].to_numpy(dtype=int)
    frame["target_price_eur"] = np.where(hour == 0, 3.0 * frame[column].to_numpy(), 20.0)
    origin = frame["origin_at_utc"].iloc[-1]
    batch = TrainingBatch(features=frame, refit_origin_at_utc=origin, label_availability_cutoff_utc=origin)
    pooled = RestrictedRidge(0.1, architecture=RIDGE_POOLED, hours=(0, 1), min_rows=10)
    hourly = RestrictedRidge(0.1, architecture=RIDGE_HOURLY, hours=(0, 1), min_rows=10)
    pooled.fit(batch)
    hourly.fit(batch)
    predict = frame.drop(columns=["target_price_eur", "label_available_at_utc"])
    bumped = predict.copy()
    bumped[column] = bumped[column] + 1.0
    pooled_delta = (pooled.predict(bumped).point - pooled.predict(predict).point).to_numpy()
    hourly_delta = (hourly.predict(bumped).point - hourly.predict(predict).point).to_numpy()
    finite = pooled_delta[np.isfinite(pooled_delta)]
    assert finite.size > 1
    np.testing.assert_allclose(finite, finite[0])
    assert abs(float(finite[0])) > 0.2
    hour_0 = hourly_delta[hour == 0]
    hour_1 = hourly_delta[hour == 1]
    assert abs(float(np.nanmean(hour_0)) - float(np.nanmean(hour_1))) > 0.5


def test_daily_continuation_matches_the_full_walk() -> None:
    prices = _prices(date(2024, 1, 1), date(2024, 2, 5), price=9.0)
    features = build_feature_frame(PriceBook.from_frame(prices), _days(date(2024, 1, 1), date(2024, 2, 5)))
    factory = PersistenceWithErrorQuantiles
    full = walk_forward(features, factory, refit="daily")
    cut = date(2024, 1, 20)
    early = walk_forward(selection_history(features, cut), factory, refit="daily")
    late = walk_forward(features, factory, refit="daily", predict_delivery_start=cut)
    combined = pd.concat([early, late], ignore_index=True)
    full_points = full.sort_values("delivery_time_utc")["point"].to_numpy()
    combined_points = combined.sort_values("delivery_time_utc")["point"].to_numpy()
    np.testing.assert_allclose(combined_points, full_points)
    try:
        walk_forward(features, factory, refit="weekly", predict_delivery_start=cut)
    except ValueError as exc:
        assert "daily" in str(exc)
    else:
        raise AssertionError("a weekly model cannot resume at a later delivery date")


def test_training_positions_match_the_eligibility_rule() -> None:
    prices = _prices(date(2024, 4, 1), date(2024, 4, 20), price=4.0)
    features = build_feature_frame(PriceBook.from_frame(prices), _days(date(2024, 4, 2), date(2024, 4, 20)))
    issued = walk_forward(features, PersistenceWithErrorQuantiles, refit="daily")
    origin = issued["origin_at_utc"].iloc[-1].to_pydatetime()
    ordered = features.sort_values(["origin_at_utc", "delivery_time_utc"])
    expected = eligible_training_rows(ordered, refit_origin_at_utc=origin)
    assert len(expected) > 0
    assert issued["training_label_count"].iloc[-1] == len(expected)


def test_fit_cache_repeats_an_identical_sample_only() -> None:
    cache = FitCache()
    design = np.column_stack([np.linspace(-1.0, 1.0, 20), np.linspace(0.0, 2.0, 20)])
    target = design[:, 0] * 2.0
    first = fit_penalised(design, target, alphas=(1e-3, 1.0), l1_ratio=1.0, cache=cache)
    second = fit_penalised(design, target, alphas=(1e-3, 1.0), l1_ratio=1.0, cache=cache)
    changed = fit_penalised(design, target + 1.0, alphas=(1e-3, 1.0), l1_ratio=1.0, cache=cache)
    assert cache.hits == 1
    assert cache.misses == 2
    np.testing.assert_allclose(first.coef, second.coef)
    assert first.intercept != changed.intercept


def test_smoke_plan_is_bounded_and_is_not_a_finding() -> None:
    plan = smoke_plan()
    assert (plan.delivery_end - plan.delivery_start).days <= 120
    assert plan.transforms == ("identity",)
    assert plan.windows == (("expanding", None),)
    assert plan.l1_ratios == (0.5,)
    assert plan.empirical_dk1_results is False
    assert plan.smoke_run is True


def test_p2_points_ignore_the_lear_design(tmp_path) -> None:
    prices = _prices(date(2024, 5, 1), date(2024, 6, 15), price=-4.0)
    book = PriceBook.from_frame(prices)
    days = _days(date(2024, 5, 2), date(2024, 6, 15))
    base = build_feature_frame(book, days)
    extended = attach_lear_profiles(base, book)
    plain = walk_forward(base, lambda: RidgeAutoregression(1.0))
    with_lear = walk_forward(extended, lambda: RidgeAutoregression(1.0))
    pd.testing.assert_series_equal(plain["point"].reset_index(drop=True), with_lear["point"].reset_index(drop=True))
    assert plain["model_id"].unique().tolist() == ["P2"]
    assert len(plain["refit_origin_at_utc"].unique()) < len(
        walk_forward(base, lambda: RidgeAutoregression(1.0), refit="daily")["refit_origin_at_utc"].unique()
    )


def _stamp(hour: int) -> pd.Timestamp:
    return pd.Timestamp(datetime(2024, 6, 1, hour, tzinfo=UTC))


def _candidate_frame(stamps: list[pd.Timestamp], *, point: float, target: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "delivery_time_utc": stamps,
            "point": np.full(len(stamps), point),
            "target_price_eur": target,
        }
    )


def _flat_design_frame() -> pd.DataFrame:
    prices = _prices(date(2024, 3, 1), date(2024, 4, 20), price=10.0)
    book = PriceBook.from_frame(prices)
    days = _days(date(2024, 3, 10), date(2024, 4, 20))
    frame = attach_lear_profiles(build_feature_frame(book, days), book)
    hour = frame["local_hour"].to_numpy(dtype=int)
    frame = frame.loc[np.isin(hour, [0, 1])].copy()
    frame["target_price_eur"] = np.where(frame["local_hour"].to_numpy(dtype=int) == 0, 0.0, 20.0)
    return frame


def _prices(start: date, end: date, *, price: float | None = None, price_for=None) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for day in _days(start, end):
        horizon = delivery_horizon(day)
        for slot in horizon.hourly:
            value = price if price_for is None else price_for(slot.local_hour, slot.local_hour_occurrence)
            rows.append(
                {
                    "delivery_time_utc": slot.delivery_time_utc,
                    "price_eur": value,
                    "completeness": "complete",
                    "original_resolution": "PT1H",
                }
            )
    return pd.DataFrame(rows)
