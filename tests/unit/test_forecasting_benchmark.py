"""Offline tests for the point-in-time price-history engine."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from dk1_power.data.timestamps import DAYAHEAD_FIRST_QUARTER_UTC, ELSPOT_FINAL_HOUR_UTC
from dk1_power.forecasting.asof import derive_from_inputs, select_asof
from dk1_power.forecasting.benchmark import run_price_history_benchmark, selection_history
from dk1_power.forecasting.contract import InformationRecord
from dk1_power.forecasting.evaluate import common_point_index, pinball_loss, point_metrics
from dk1_power.forecasting.harness import eligible_training_rows, walk_forward
from dk1_power.forecasting.models import PersistenceWithErrorQuantiles, _quantile_row
from dk1_power.forecasting.origin import delivery_horizon, elapsed_hours
from dk1_power.forecasting.periods import PERIOD_ROLE, period_name
from dk1_power.forecasting.physical_contract import (
    SETTLEMENT_EMBARGO_EVIDENCE,
    issue_base_forecast,
    reconstructed_settlement_available_at,
)
from dk1_power.forecasting.prices import (
    PriceBook,
    PriceObservation,
    build_feature_frame,
    market_resolution,
    price_vintage,
    reconstructed_auction_available_at,
)
from dk1_power.forecasting.reasons import ReasonCode


def test_winter_and_summer_origins_store_gate_in_utc() -> None:
    winter = delivery_horizon(date(2024, 1, 15))
    summer = delivery_horizon(date(2024, 7, 15))
    assert winter.origin_at_utc == datetime(2024, 1, 14, 10, 0, tzinfo=UTC)
    assert winter.gate_closure_at_utc == datetime(2024, 1, 14, 11, 0, tzinfo=UTC)
    assert summer.origin_at_utc == datetime(2024, 7, 14, 9, 0, tzinfo=UTC)
    assert summer.gate_closure_at_utc == datetime(2024, 7, 14, 10, 0, tzinfo=UTC)
    assert winter.gate_closure_at_utc - winter.origin_at_utc == timedelta(hours=1)
    assert summer.gate_closure_at_utc - summer.origin_at_utc == timedelta(hours=1)
    assert winter.hour_count == 24
    assert summer.quarter_count == 96
    assert winter.hourly[0].horizon_hours == 13.0
    assert elapsed_hours(summer.origin_at_utc, summer.hourly[-1].delivery_time_utc) == 36.0


def test_spring_and_autumn_horizons_keep_repeated_hours() -> None:
    spring = delivery_horizon(date(2026, 3, 29))
    autumn = delivery_horizon(date(2026, 10, 25))
    assert spring.hour_count == 23
    assert spring.quarter_count == 92
    assert autumn.hour_count == 25
    assert autumn.quarter_count == 100
    assert spring.hourly[0].horizon_hours == 13.0
    assert spring.hourly[-1].horizon_hours == 35.0
    assert autumn.hourly[0].horizon_hours == 13.0
    assert autumn.hourly[-1].horizon_hours == 37.0
    assert all(slot.local_hour != 2 for slot in spring.hourly)
    repeated = [slot for slot in autumn.hourly if slot.local_hour == 2]
    assert len(repeated) == 2
    assert repeated[0].delivery_time_utc != repeated[1].delivery_time_utc
    assert repeated[0].local_hour_occurrence == 1
    assert repeated[1].local_hour_occurrence == 2
    assert len({slot.delivery_time_utc for slot in autumn.hourly}) == 25


def test_asof_selects_latest_eligible_vintage_and_rejects_the_future() -> None:
    delivery = datetime(2024, 1, 10, 0, 0, tzinfo=UTC)
    origin = datetime(2024, 1, 9, 10, 0, tzinfo=UTC)
    early = _record("early", delivery, 10.0, datetime(2024, 1, 8, 17, 0, tzinfo=UTC))
    late = _record("late", delivery, 12.0, datetime(2024, 1, 9, 9, 0, tzinfo=UTC))
    future = _record("future", delivery, 99.0, datetime(2024, 1, 9, 18, 0, tzinfo=UTC))
    selected = select_asof(
        [early, future, late],
        origin_at_utc=origin,
        delivery_time_utc=delivery,
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        unit="EUR/MWh",
        track="reconstructed",
    )
    assert selected.selected is not None
    assert selected.selected.vintage_id == "late"
    assert selected.selected.value == 12.0
    assert ReasonCode.FUTURE_VINTAGE in {item.reason for item in selected.exclusions}


def test_null_availability_is_rejected() -> None:
    delivery = datetime(2024, 1, 10, 0, 0, tzinfo=UTC)
    record = _record("missing-clock", delivery, 4.0, None)
    selected = select_asof(
        [record],
        origin_at_utc=datetime(2024, 1, 11, 0, 0, tzinfo=UTC),
        delivery_time_utc=delivery,
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        unit="EUR/MWh",
        track="reconstructed",
    )
    assert selected.selected is None
    assert selected.primary_reason == ReasonCode.UNKNOWN_AVAILABILITY


def test_conflicting_duplicate_vintages_select_nothing() -> None:
    delivery = datetime(2024, 1, 10, 0, 0, tzinfo=UTC)
    clock = datetime(2024, 1, 9, 17, 0, tzinfo=UTC)
    first = _record("same-time-a", delivery, 1.0, clock)
    second = _record("same-time-b", delivery, 2.0, clock)
    selected = select_asof(
        [first, second],
        origin_at_utc=datetime(2024, 1, 9, 18, 0, tzinfo=UTC),
        delivery_time_utc=delivery,
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        unit="EUR/MWh",
        track="reconstructed",
    )
    assert selected.selected is None
    assert selected.primary_reason == ReasonCode.CONFLICTING_DUPLICATE


def test_reconstructed_track_is_not_promoted_to_verified() -> None:
    delivery = datetime(2024, 1, 10, 0, 0, tzinfo=UTC)
    record = _record("recon", delivery, 5.0, datetime(2024, 1, 9, 17, 0, tzinfo=UTC))
    verified_query = select_asof(
        [record],
        origin_at_utc=datetime(2024, 1, 9, 18, 0, tzinfo=UTC),
        delivery_time_utc=delivery,
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        unit="EUR/MWh",
        track="verified",
    )
    assert verified_query.selected is None
    assert verified_query.primary_reason == ReasonCode.TRACK_NOT_ALLOWED


def test_derived_feature_inherits_latest_weaker_track() -> None:
    delivery = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
    origin = datetime(2024, 5, 31, 9, 0, tzinfo=UTC)
    verified = InformationRecord(
        series_id="calendar",
        definition_id="civil",
        delivery_time_utc=delivery,
        value=1.0,
        unit="indicator",
        initialised_at_utc=None,
        published_at_utc=datetime(2020, 1, 1, tzinfo=UTC),
        retrieved_at_utc=None,
        vintage_id="calendar",
        earliest_eligible_at_utc=datetime(2020, 1, 1, tzinfo=UTC),
        availability_track="verified",
        availability_evidence="civil calendar",
    )
    reconstructed = _record("price", delivery, 40.0, datetime(2024, 5, 31, 8, 0, tzinfo=UTC))
    verified_selection = select_asof(
        [verified],
        origin_at_utc=origin,
        delivery_time_utc=delivery,
        series_id="calendar",
        definition_id="civil",
        unit="indicator",
        track="verified",
    )
    price_selection = select_asof(
        [reconstructed],
        origin_at_utc=origin,
        delivery_time_utc=delivery,
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        unit="EUR/MWh",
        track="reconstructed",
    )
    derived = derive_from_inputs(
        series_id="derived.spread",
        definition_id="civil",
        unit="indicator",
        delivery_time_utc=delivery,
        value=41.0,
        inputs=[verified_selection, price_selection],
        origin_at_utc=origin,
        vintage_id="derived-1",
    )
    assert derived.selected is not None
    assert derived.selected.availability_track == "reconstructed"
    assert derived.selected.earliest_eligible_at_utc == datetime(2024, 5, 31, 8, 0, tzinfo=UTC)
    assert derived.selected.published_at_utc is None
    empty = select_asof(
        [],
        origin_at_utc=origin,
        delivery_time_utc=delivery,
        series_id="x",
        definition_id="y",
        unit="EUR/MWh",
        track="reconstructed",
    )
    missing = derive_from_inputs(
        series_id="derived.spread",
        definition_id="civil",
        unit="indicator",
        delivery_time_utc=delivery,
        value=1.0,
        inputs=[verified_selection, empty],
        origin_at_utc=origin,
        vintage_id="derived-missing",
    )
    assert missing.selected is None
    assert missing.primary_reason == ReasonCode.MISSING_INPUT


def test_retrieval_time_is_not_an_auction_publication_time() -> None:
    delivery = datetime(2024, 6, 2, 0, 0, tzinfo=UTC)
    retrieved = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    observation = PriceObservation(
        delivery_time_utc=delivery,
        price_eur=15.0,
        completeness="complete",
        original_resolution="PT1H",
        retrieved_at_utc=retrieved,
        vintage_id="batch-1",
        market_resolution="native_hourly",
    )
    vintage = price_vintage(observation)
    assert vintage is not None
    assert vintage.published_at_utc is None
    assert vintage.retrieved_at_utc == retrieved
    assert vintage.earliest_eligible_at_utc == reconstructed_auction_available_at(delivery)
    assert vintage.earliest_eligible_at_utc != vintage.retrieved_at_utc
    assert vintage.availability_track == "reconstructed"
    assert vintage.earliest_eligible_at_utc != delivery


def test_twenty_five_hour_day_rejects_utc_lag_that_lands_on_the_target_day() -> None:
    frame = _price_frame(date(2026, 10, 20), date(2026, 10, 27), price=30.0)
    features = build_feature_frame(PriceBook.from_frame(frame), [date(2026, 10, 25)])
    last = features.iloc[-1]
    first = features.iloc[0]
    assert int(last["hour_count"]) == 25
    assert last["lag_utc_24h_reason"] == ReasonCode.TARGET_DAY_LAG.value
    assert pd.isna(last["lag_utc_24h"])
    assert last["delivery_time_utc"] - timedelta(hours=24) == first["delivery_time_utc"]
    assert last["prev_delivery_day_same_clock_reason"] == ReasonCode.SELECTED.value
    assert last["prev_delivery_day_same_clock"] == 30.0


def test_missing_prices_stay_missing() -> None:
    frame = _price_frame(date(2024, 1, 10), date(2024, 1, 13), price=20.0)
    gap = datetime(2024, 1, 11, 12, 0, tzinfo=UTC)
    frame.loc[frame["delivery_time_utc"] == gap, "price_eur"] = np.nan
    frame.loc[frame["delivery_time_utc"] == gap, "completeness"] = "incomplete"
    features = build_feature_frame(PriceBook.from_frame(frame), [date(2024, 1, 12)])
    lagged = features.loc[features["delivery_time_utc"] == gap + timedelta(hours=24)].iloc[0]
    assert pd.isna(lagged["lag_utc_24h"])
    assert lagged["lag_utc_24h"] != 0
    assert lagged["lag_utc_24h_reason"] == ReasonCode.NO_ELIGIBLE_VINTAGE.value


def test_negative_prices_are_retained_in_features_and_quantiles() -> None:
    frame = _price_frame(date(2024, 2, 1), date(2024, 2, 20), price=-12.5)
    features = build_feature_frame(PriceBook.from_frame(frame), [date(2024, 2, 10)])
    assert (features["target_price_eur"] < 0).all()
    assert (features["lag_utc_48h"] < 0).all()
    values = _quantile_row(np.array([-20.0, -10.0, -5.0, -1.0, 0.0, 4.0]))
    assert values[0] < 0
    assert list(values) == sorted(values)


def test_pinball_and_market_resolution_boundary() -> None:
    assert pinball_loss(pd.Series([1.0]), pd.Series([0.0]), 0.5) == 0.5
    assert market_resolution(ELSPOT_FINAL_HOUR_UTC) == "native_hourly"
    assert market_resolution(DAYAHEAD_FIRST_QUARTER_UTC) == "quarter_hour_arithmetic_mean"
    frame = pd.DataFrame(
        [
            {
                "delivery_time_utc": ELSPOT_FINAL_HOUR_UTC,
                "price_eur": 92.54,
                "completeness": "complete",
                "original_resolution": "PT1H",
            },
            {
                "delivery_time_utc": DAYAHEAD_FIRST_QUARTER_UTC,
                "price_eur": 91.5649985,
                "completeness": "complete",
                "original_resolution": "PT15M",
            },
        ]
    )
    features = build_feature_frame(
        PriceBook.from_frame(frame),
        [date(2025, 9, 30), date(2025, 10, 1)],
    )
    native = features.loc[features["delivery_time_utc"] == ELSPOT_FINAL_HOUR_UTC].iloc[0]
    averaged = features.loc[features["delivery_time_utc"] == DAYAHEAD_FIRST_QUARTER_UTC].iloc[0]
    assert native["market_resolution"] == "native_hourly"
    assert native["is_quarter_hour_regime"] == 0.0
    assert averaged["market_resolution"] == "quarter_hour_arithmetic_mean"
    assert averaged["is_quarter_hour_regime"] == 1.0
    assert averaged["target_price_eur"] == 91.5649985


def test_training_labels_stop_at_the_refit_origin() -> None:
    frame = _feature_stub()
    cutoff = datetime(2024, 1, 5, 10, 0, tzinfo=UTC)
    eligible = eligible_training_rows(frame, refit_origin_at_utc=cutoff, window="rolling", rolling_days=3650)
    assert len(eligible) == 1
    assert eligible.iloc[0]["target_price_eur"] == 10.0
    assert not any(eligible["label_available_at_utc"] > cutoff)


def test_short_history_is_not_rejected_for_a_three_year_window() -> None:
    frame = _feature_stub()
    eligible = eligible_training_rows(
        frame,
        refit_origin_at_utc=datetime(2024, 1, 8, 10, 0, tzinfo=UTC),
        window="rolling",
        rolling_days=3 * 365,
    )
    assert len(eligible) == 2


def test_future_prices_do_not_change_an_earlier_forecast() -> None:
    frame = _price_frame(date(2024, 3, 1), date(2024, 3, 21), price=25.0)
    early = _issued_points(frame)
    mutated = frame.copy()
    mutated.loc[mutated["delivery_time_utc"] == mutated["delivery_time_utc"].max(), "price_eur"] = -400.0
    revised = _issued_points(mutated)
    pd.testing.assert_series_equal(early, revised)


def test_walk_forward_periods_do_not_call_2025_or_2026_untouched() -> None:
    assert period_name(date(2023, 6, 1)) == "specification"
    assert period_name(date(2024, 6, 1)) == "hyperparameter_selection"
    assert period_name(date(2025, 6, 1)) == "pseudo_out_of_sample"
    assert period_name(date(2026, 6, 1)) == "stress"
    assert period_name(date(2027, 1, 1)) == "prospective"
    assert "already described" in PERIOD_ROLE["pseudo_out_of_sample"]
    assert "already described" in PERIOD_ROLE["stress"]
    assert "untouched outcomes" in PERIOD_ROLE["pseudo_out_of_sample"]
    history = pd.DataFrame(
        {
            "delivery_local_date": [date(2024, 12, 31), date(2025, 1, 1)],
            "target_price_eur": [1.0, 10_000.0],
        }
    )
    kept = selection_history(history, date(2025, 1, 1))
    assert list(kept["delivery_local_date"]) == [date(2024, 12, 31)]


def test_common_scored_sample_drops_hours_a_model_missed() -> None:
    origin = datetime(2024, 4, 2, 9, 0, tzinfo=UTC)
    first = datetime(2024, 4, 2, 22, 0, tzinfo=UTC)
    second = datetime(2024, 4, 2, 23, 0, tzinfo=UTC)
    rows = []
    for model, points in (("P0", [1.0, np.nan]), ("P1", [2.0, 3.0])):
        for delivery, point in zip((first, second), points, strict=True):
            rows.append(
                {
                    "model_id": model,
                    "origin_at_utc": origin,
                    "delivery_time_utc": delivery,
                    "target_price_eur": 4.0,
                    "point": point,
                }
            )
    predictions = pd.DataFrame(rows)
    shared = common_point_index(predictions, ("P0", "P1"))
    assert len(predictions.loc[shared, "delivery_time_utc"].unique()) == 1
    metrics = point_metrics(pd.Series([4.0, -2.0]), pd.Series([1.0, -1.0]))
    assert metrics["mean_error"] == 1.0
    assert metrics["mae"] == 2.0


def test_physical_contract_accepts_a_short_sample_and_refuses_reconciliation() -> None:
    origin = datetime(2024, 5, 1, 9, 0, tzinfo=UTC)
    delivery = datetime(2024, 5, 1, 22, 0, tzinfo=UTC)
    embargo = reconstructed_settlement_available_at(delivery)
    assert embargo > delivery
    record = issue_base_forecast(
        model_id="base",
        model_version="test",
        series_id="offshore",
        definition_id="settlement_offshore",
        node_level="technology",
        origin_at_utc=origin,
        delivery_time_utc=delivery,
        horizon_hours=13.0,
        availability_track="reconstructed",
        availability_evidence=SETTLEMENT_EMBARGO_EVIDENCE,
        training_available_through_utc=embargo,
        training_label_count=48,
        base_point=100.0,
        covariance_horizon_hours=13.0,
        covariance_estimator=None,
    )
    assert record.reconciled_point is None
    assert record.training_label_count == 48
    with pytest.raises(ValueError, match="publication timestamp"):
        issue_base_forecast(
            model_id="base",
            model_version="test",
            series_id="offshore",
            definition_id="settlement_offshore",
            node_level="technology",
            origin_at_utc=origin,
            delivery_time_utc=delivery,
            horizon_hours=13.0,
            availability_track="verified",
            availability_evidence="verified vintage",
            training_available_through_utc=embargo,
            training_label_count=48,
            base_point=100.0,
        )


def test_end_to_end_benchmark_on_a_fixture_is_not_a_dk1_finding(tmp_path) -> None:
    frame = _price_frame(date(2023, 12, 15), date(2024, 1, 20), price=40.0)
    frame.loc[frame.index[10], "price_eur"] = -8.0
    manifest = run_price_history_benchmark(
        frame,
        tmp_path,
        empirical_dk1_results=False,
        alphas=(1.0, 10.0),
    )
    assert manifest["empirical_dk1_results"] is False
    assert manifest["scores_are_dk1_findings"] is False
    assert manifest["minimum_training_years_enforced"] is False
    assert manifest["negative_price_probability_reported"] is False
    predictions = pd.read_parquet(tmp_path / "predictions.parquet")
    assert set(predictions["model_id"]) == {"P0", "P1", "P2"}
    assert predictions["target_price_eur"].min() < 0
    assert not (predictions["model_id"].eq("P2") & predictions["q10"].notna()).any()
    prospective = pd.read_parquet(tmp_path / "prospective_log.parquet")
    assert prospective.empty
    assert (tmp_path / "evaluation.csv").exists()
    assert (tmp_path / "selection.json").exists()
    scored = pd.read_csv(tmp_path / "evaluation.csv")
    common = scored.loc[(scored["sample"] == "common") & (scored["slice"] == "all")]
    assert set(common["model_id"]) == {"P0", "P1", "P2"}
    assert common["n"].nunique() == 1


def _issued_points(frame: pd.DataFrame) -> pd.Series:
    features = build_feature_frame(PriceBook.from_frame(frame), sorted(set(frame["delivery_local_date"])))
    predictions = walk_forward(features, PersistenceWithErrorQuantiles)
    early_origin = predictions["origin_at_utc"].min()
    issued = predictions.loc[predictions["origin_at_utc"] == early_origin, "point"].reset_index(drop=True)
    return issued


def _price_frame(start: date, end: date, *, price: float) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    day = start
    while day < end:
        horizon = delivery_horizon(day)
        for slot in horizon.hourly:
            resolution = "PT15M" if slot.delivery_time_utc >= DAYAHEAD_FIRST_QUARTER_UTC else "PT1H"
            rows.append(
                {
                    "delivery_time_utc": slot.delivery_time_utc,
                    "price_eur": price,
                    "completeness": "complete",
                    "original_resolution": resolution,
                    "delivery_local_date": day,
                }
            )
        day += timedelta(days=1)
    return pd.DataFrame(rows)


def _feature_stub() -> pd.DataFrame:
    first = datetime(2024, 1, 2, 23, 0, tzinfo=UTC)
    second = datetime(2024, 1, 4, 23, 0, tzinfo=UTC)
    return pd.DataFrame(
        [
            {
                "delivery_time_utc": first,
                "delivery_local_date": date(2024, 1, 3),
                "origin_at_utc": datetime(2024, 1, 2, 10, 0, tzinfo=UTC),
                "target_price_eur": 10.0,
                "label_available_at_utc": datetime(2024, 1, 2, 17, 0, tzinfo=UTC),
            },
            {
                "delivery_time_utc": second,
                "delivery_local_date": date(2024, 1, 5),
                "origin_at_utc": datetime(2024, 1, 4, 10, 0, tzinfo=UTC),
                "target_price_eur": 50.0,
                "label_available_at_utc": datetime(2024, 1, 6, 17, 0, tzinfo=UTC),
            },
        ]
    )


def _record(vintage_id: str, delivery: datetime, value: float, eligible: datetime | None) -> InformationRecord:
    return InformationRecord(
        series_id="DK1.price_hour_eur",
        definition_id="dk1_hourly_price_eur_mwh",
        delivery_time_utc=delivery,
        value=value,
        unit="EUR/MWh",
        initialised_at_utc=None,
        published_at_utc=None,
        retrieved_at_utc=None,
        vintage_id=vintage_id,
        earliest_eligible_at_utc=eligible,
        availability_track="reconstructed",
        availability_evidence="test reconstructed clock",
    )
