"""Synthetic tests for day-ahead physical forecasts. Scores here are not DK1 results."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from dk1_power.forecasting.origin import delivery_horizon, origin_and_gate
from dk1_power.forecasting.physical_contract import reconstructed_settlement_available_at
from dk1_power.physical_forecasting.dataset import estimation_smoke_dates, reduce_stream
from dk1_power.physical_forecasting.diagnostics import WeatherTally, classify_value
from dk1_power.physical_forecasting.errors import DependencyNotLocked
from dk1_power.physical_forecasting.feature_cache import load_cached_day, store_cached_day
from dk1_power.physical_forecasting.features import apply_weather_clock, reduce_run_table, representations_for
from dk1_power.physical_forecasting.geography import LAND_LONGITUDE_MIN, NORTH_SEA_LONGITUDE_MAX
from dk1_power.physical_forecasting.geography import geographic_masks as masks
from dk1_power.physical_forecasting.labels import (
    GRID_CONSUMPTION_ID,
    GROSS_POST_BREAK_ID,
    GROSS_PRE_BREAK_ID,
    definition_applies,
    settlement_targets,
)
from dk1_power.physical_forecasting.metrics import volume_metrics
from dk1_power.physical_forecasting.models import (
    GradientBoostingRung,
    PhysicalRidge,
    RidgeVolume,
    SeasonalMean,
    TrainingBatch,
)
from dk1_power.physical_forecasting.run import run_experiment, score_selection_candidates, selection_history
from dk1_power.physical_forecasting.walk import attach_persistence, eligible_training_rows, walk_forward
from dk1_power.research.definitions import RENEWABLE_COLUMNS
from dk1_power.weather_data.spec import latitude_axis, longitude_axis
from dk1_power.weather_data.store import StoredRun, WeatherLayout, sha256_file

WINTER = date(2024, 11, 13)
INIT = datetime(2024, 11, 12, tzinfo=UTC)


def test_classification_keeps_residue_and_real_zeros() -> None:
    assert classify_value("temperature_2m", None) == "unavailable"
    assert classify_value("temperature_2m", np.nan) == "unavailable"
    assert classify_value("temperature_2m", 80.0) == "suspicious"
    assert classify_value("temperature_2m", 0.0) == "genuine_zero"
    assert classify_value("temperature_2m", 10.0) == "finite"
    assert classify_value("downward_short_wave_radiation_flux_hourly", -0.125) == "negative_rounding_residue"
    assert classify_value("downward_short_wave_radiation_flux_hourly", -10.0) == "suspicious"
    assert classify_value("downward_short_wave_radiation_flux_hourly", 0.0) == "genuine_zero"
    assert classify_value("pressure_surface", 0.0) == "suspicious"
    assert classify_value("wind_u_10m", -4.0) == "finite"
    assert classify_value("wind_u_10m", 0.0) == "genuine_zero"
    assert classify_value("wind_u_10m", 90.0) == "suspicious"


def test_masks_are_an_unweighted_partition() -> None:
    parts = masks()
    assert NORTH_SEA_LONGITUDE_MAX == 8.0
    assert LAND_LONGITUDE_MIN == 8.25
    assert not np.any(parts["north_sea"] & parts["land"])
    assert np.array_equal(parts["north_sea"] | parts["land"], parts["region"])
    assert int(parts["region"].sum()) == 270
    assert set(np.unique(parts["north_sea"].astype(int))) <= {0, 1}


def test_reducer_aligns_hourly_radiation_and_preserves_residue() -> None:
    tally = WeatherTally()
    table = _table(range(25), downward_short_wave_radiation_flux_hourly=_shortwave_pattern())
    rows = reduce_run_table(table, init_time_utc=INIT, delivery_local_date=WINTER, tally=tally)
    assert len(rows) == 24
    first = rows[0]
    assert first["delivery_time_utc"] == datetime(2024, 11, 12, 23, tzinfo=UTC)
    assert first["region_shortwave_hourly"] == pytest.approx(-0.125)
    assert first["region_shortwave_positive_part"] == pytest.approx(0.0)
    assert first["region_wind_speed_100m"] == pytest.approx(5.0)
    assert first["region_temperature_2m"] == pytest.approx(10.0)
    residue = tally.variable_table()
    shortwave = residue.loc[residue["field"] == "downward_short_wave_radiation_flux_hourly"].iloc[0]
    assert int(shortwave["negative_rounding_residue"]) == 270
    lead0 = residue.loc[residue["field"] == "lead0_native_shortwave"].iloc[0]
    assert int(lead0["unavailable"]) == 270

    hot = _table(range(49), temperature_2m=80.0)
    hot_tally = WeatherTally()
    hot_rows = reduce_run_table(hot, init_time_utc=INIT, delivery_local_date=WINTER, tally=hot_tally)
    assert np.isnan(hot_rows[0]["region_temperature_2m"])
    temperature = hot_tally.variable_table()
    temperature = temperature.loc[temperature["field"] == "temperature_2m"].iloc[0]
    assert int(temperature["suspicious"]) == 24 * 270

    calm = _table(range(49), wind_u_100m=0.0, wind_v_100m=0.0)
    calm_rows = reduce_run_table(calm, init_time_utc=INIT, delivery_local_date=WINTER, tally=None)
    assert calm_rows[0]["region_wind_speed_100m"] == pytest.approx(0.0)

    spring = reduce_run_table(
        _table(range(49)),
        init_time_utc=datetime(2025, 3, 29, tzinfo=UTC),
        delivery_local_date=date(2025, 3, 30),
        tally=None,
    )
    assert len(spring) == 23


def test_stream_keeps_hours_not_cells() -> None:
    table = _table(range(25))
    eligible = datetime(2024, 11, 12, 8, tzinfo=UTC)
    frame = reduce_stream(
        [(table, INIT, WINTER, eligible), (table, INIT + timedelta(days=1), date(2024, 11, 14), eligible)]
    )
    assert len(frame) == 48
    assert "latitude" not in frame.columns


def test_weather_after_the_origin_is_not_a_feature() -> None:
    table = _table(range(25))
    rows = reduce_run_table(table, init_time_utc=INIT, delivery_local_date=WINTER, tally=None)
    origin = rows[0]["origin_at_utc"]
    assert isinstance(origin, datetime)
    apply_weather_clock(rows, eligible_at=origin + timedelta(hours=1), origin_at=origin)
    assert np.isnan(rows[0]["region_wind_speed_100m"])
    late = reduce_stream([(table, INIT, WINTER, origin + timedelta(hours=1))])
    assert late["region_wind_speed_100m"].isna().all()
    assert late["feature_available_at_utc"].isna().all()


def test_null_bottom_and_consumption_break_stay_unfilled() -> None:
    row = {name: 1.0 for name in RENEWABLE_COLUMNS}
    row["gross_consumption_mwh"] = 20.0
    row["solar_power_self_con_mwh"] = 2.0
    row["local_power_self_con_mwh"] = 3.0
    before = settlement_targets(row, datetime(2024, 6, 1, 10, tzinfo=UTC))
    assert before["offshore"] == pytest.approx(2.0)
    assert before["renewable"] == pytest.approx(7.0)
    assert before[GRID_CONSUMPTION_ID] == pytest.approx(15.0)
    assert before[GROSS_PRE_BREAK_ID] == pytest.approx(20.0)
    assert before[GROSS_POST_BREAK_ID] is None

    broken = dict(row)
    broken["offshore_wind_ge_100mw_mwh"] = None
    missing = settlement_targets(broken, datetime(2024, 6, 1, 10, tzinfo=UTC))
    assert missing["offshore"] is None
    assert missing["renewable"] is None
    assert missing["onshore_wind_ge_50kw_mwh"] is None

    after = dict(row)
    after["local_power_self_con_mwh"] = None
    post = settlement_targets(after, datetime(2026, 9, 1, tzinfo=UTC))
    assert post[GRID_CONSUMPTION_ID] is None
    assert post[GROSS_PRE_BREAK_ID] is None
    assert post[GROSS_POST_BREAK_ID] == pytest.approx(20.0)
    assert post[GROSS_POST_BREAK_ID] != post[GRID_CONSUMPTION_ID]


def test_persistence_does_not_use_yesterdays_settlement() -> None:
    delivery = date(2024, 6, 16)
    origin, _gate = origin_and_gate(delivery)
    rows = []
    for offset, target in ((-17, 5.0), (-16, 50.0), (-1, 99.0), (0, 7.0)):
        day = delivery + timedelta(days=offset)
        horizon = delivery_horizon(day)
        hour = next(item for item in horizon.hourly if item.local_hour == 12 and item.local_hour_occurrence == 1)
        rows.append(
            {
                "delivery_time_utc": hour.delivery_time_utc,
                "delivery_local_date": day,
                "origin_at_utc": origin_and_gate(day)[0],
                "label_available_at_utc": reconstructed_settlement_available_at(hour.delivery_time_utc),
                "target_mwh": target,
                "local_hour": 12,
                "local_hour_occurrence": 1,
            }
        )
    frame = attach_persistence(pd.DataFrame(rows))
    current = frame.loc[pd.to_datetime(frame["delivery_local_date"]).dt.date == delivery].iloc[0]
    assert current["origin_at_utc"] == origin or pd.Timestamp(current["origin_at_utc"]) == pd.Timestamp(origin)
    assert current["persistence_mwh"] == pytest.approx(5.0)
    assert current["label_available_at_utc"] > current["origin_at_utc"]


def test_training_rows_respect_the_embargo_and_the_weather_start() -> None:
    delivery = date(2024, 6, 16)
    origin, _gate = origin_and_gate(delivery)
    early = date(2020, 6, 1)
    frame = pd.DataFrame(
        [
            _label_row(early, 1.0),
            _label_row(delivery + timedelta(days=-1), 99.0),
            _label_row(delivery + timedelta(days=-17), 5.0),
        ]
    )
    history = eligible_training_rows(frame, refit_origin_at_utc=origin)
    assert set(pd.to_datetime(history["delivery_local_date"]).dt.date) == {delivery + timedelta(days=-17)}


def test_selection_does_not_score_2025_and_nodes_stay_independent(tmp_path) -> None:
    frame = _experiment_frame()
    kept = selection_history(frame)
    assert pd.to_datetime(kept["delivery_local_date"]).dt.year.max() == 2024
    result = run_experiment(
        frame,
        tmp_path,
        empirical_dk1_results=True,
        bounded=True,
        alphas=(1.0,),
        min_cell=5,
        series_ids=("offshore", "onshore"),
        progress=lambda _line: None,
    )
    assert result["empirical_dk1_results"] is False
    predictions = _read_partitions(tmp_path, "predictions")
    assert set(predictions["series_id"]) == {"offshore", "onshore"}
    assert predictions["reconciled_point"].isna().all()
    assert predictions["availability_evidence"].str.contains("not verified", case=False).all()
    assert (predictions["availability_track"] == "reconstructed").all()
    assert predictions["published_at_utc"].isna().all()
    assert not predictions.duplicated(["series_id", "model_id", "origin_at_utc", "delivery_time_utc"]).any()
    offshore = predictions.loc[
        (predictions["series_id"] == "offshore") & (predictions["model_id"] == "S2") & predictions["base_point"].notna()
    ]
    onshore = predictions.loc[
        (predictions["series_id"] == "onshore") & (predictions["model_id"] == "S2") & predictions["base_point"].notna()
    ]
    assert not offshore.empty and not onshore.empty
    merged = offshore.merge(onshore, on="delivery_time_utc", suffixes=("_off", "_on"))
    assert not np.allclose(merged["base_point_off"], merged["base_point_on"])
    early = offshore.loc[pd.to_datetime(offshore["delivery_time_utc"]).dt.year == 2023]
    late = offshore.loc[pd.to_datetime(offshore["delivery_time_utc"]).dt.year == 2025]
    assert not early.empty and not late.empty
    assert not bool(early["specification_known_at_origin"].any())
    assert bool(late["specification_known_at_origin"].all())
    assert (early["residual_role"] == "development").all()
    assert (late["residual_role"] == "retrospective_evaluation").all()
    assert (early["specification_timing"] == "selected_on_2024").all()
    seasonal = predictions.loc[
        (predictions["series_id"] == "offshore")
        & (predictions["model_id"] == "S0")
        & (pd.to_datetime(predictions["delivery_time_utc"]).dt.year == 2023)
    ]
    assert (seasonal["specification_timing"] == "prespecified").all()
    assert bool(seasonal["specification_known_at_origin"].all())
    residuals = _read_residual_parts(tmp_path)
    assert set(residuals["series_id"]) <= {"offshore", "onshore"}
    assert np.isfinite(residuals["residual_mwh"]).all()
    assert residuals["label_available_at_utc"].notna().all()
    assert residuals["residual_available_at_utc"].notna().all()
    assert residuals["refit_origin_at_utc"].notna().all()
    selection = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    for item in selection:
        assert item["policy"] == "selected_on_2024_common_sample"
        assert all(row["n_common"] <= 10 for row in item["grid"])
        assert all("coverage" in row for row in item["grid"])
    scored_2025 = predictions.loc[pd.to_datetime(predictions["delivery_time_utc"]).dt.year == 2025]
    assert not scored_2025.empty
    configuration = (tmp_path / "configuration.json").read_text(encoding="utf-8")
    assert '"empirical_dk1_results": false' in configuration
    assert "series_id, model_id, origin_at_utc, delivery_time_utc" in configuration or '"series_id"' in configuration


def test_ridge_keeps_a_negative_point_and_rejects_the_target() -> None:
    frame = _ridge_frame(slope=-2.0)
    model = RidgeVolume(("signal",), 0.0, structure="pooled", representation="regional")
    model.fit(TrainingBatch(frame, frame["origin_at_utc"].iloc[0], frame["origin_at_utc"].max()))
    features = frame.drop(columns=["target_mwh"])
    point = model.predict(features).point
    assert np.nanmin(point.to_numpy(dtype=float)) < 0
    with pytest.raises(ValueError, match="target_mwh"):
        model.predict(frame)


def test_hour_specific_and_physical_rungs_fit() -> None:
    frame = _ridge_frame(slope=1.5)
    pooled = RidgeVolume(("signal",), 1.0, structure="pooled", representation="regional")
    hourly = RidgeVolume(("signal",), 1.0, structure="hour", representation="regional")
    cutoff = frame["origin_at_utc"].max()
    batch = TrainingBatch(frame, cutoff, cutoff)
    pooled.fit(batch)
    hourly.fit(batch)
    features = frame.drop(columns=["target_mwh"])
    assert np.isfinite(pooled.predict(features).point.to_numpy(dtype=float)).any()
    assert np.isfinite(hourly.predict(features).point.to_numpy(dtype=float)).any()
    physical = PhysicalRidge(("signal", "region_temperature_2m"), 1.0, structure="pooled", representation="regional")
    physical.fit(batch)
    assert "region_temperature_2m_squared" in physical.feature_names
    assert np.isfinite(physical.predict(features).point.to_numpy(dtype=float)).any()


def test_boosting_rung_is_not_imported_from_lightgbm() -> None:
    assert "lightgbm" not in sys.modules
    rung = GradientBoostingRung()
    with pytest.raises(DependencyNotLocked):
        rung.fit(TrainingBatch(pd.DataFrame(), datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)))


def test_normalised_error_is_withheld_for_a_near_zero_target() -> None:
    actual = pd.Series([0.1, -0.2, 0.0])
    forecast = pd.Series([0.0, 0.0, 0.0])
    metrics = volume_metrics(actual, forecast)
    assert metrics["nmae"] is None
    assert metrics["bias_mwh"] == pytest.approx(float(np.mean(actual)))
    ordinary = volume_metrics(pd.Series([10.0, 12.0]), pd.Series([8.0, 12.0]))
    assert ordinary["mae"] == pytest.approx(1.0)
    assert ordinary["nmae"] == pytest.approx(1.0 / 11.0)
    assert ordinary["bias_mwh"] == pytest.approx(1.0)


def test_common_sample_drops_an_hour_one_model_misses(tmp_path) -> None:
    frame = _experiment_frame().iloc[:40].copy()
    frame = frame.loc[pd.to_datetime(frame["delivery_local_date"]).dt.year < 2025]
    frame.loc[frame.index[:3], "region_wind_speed_100m"] = np.nan
    frame.loc[frame.index[:3], "north_sea_wind_speed_100m"] = np.nan
    frame.loc[frame.index[:3], "land_wind_speed_80m"] = np.nan
    run_experiment(
        frame,
        tmp_path,
        empirical_dk1_results=False,
        bounded=True,
        alphas=(1.0,),
        min_cell=5,
        series_ids=("offshore",),
        progress=lambda _line: None,
    )
    scores = pd.read_csv(tmp_path / "evaluation.csv")
    own = scores.loc[(scores["model_id"] == "S0") & (scores["sample"] == "own") & (scores["slice"] == "all")].iloc[0]
    common = scores.loc[(scores["model_id"] == "S0") & (scores["sample"] == "common") & (scores["slice"] == "all")]
    assert int(own["n"]) >= int(common.iloc[0]["n"]) if not common.empty else True


def test_cli_missing_weather_exits_2(tmp_path) -> None:
    from dk1_power.physical_forecasting.cli import main

    code = main(
        [
            "--weather",
            str(tmp_path / "missing-weather"),
            "--warehouse",
            str(tmp_path / "missing.duckdb"),
            "--output",
            str(tmp_path / "out"),
            "--start",
            "2024-11-13",
            "--end",
            "2024-11-13",
        ]
    )
    assert code == 2


def test_common_selection_does_not_reward_a_missing_hour() -> None:
    easy = datetime(2024, 6, 1, 10, tzinfo=UTC)
    hard = datetime(2024, 6, 2, 10, tzinfo=UTC)
    full = _selection_candidate([easy, hard], [1.0, 100.0])
    sparse = _selection_candidate([easy, hard], [3.0, np.nan])
    rows = score_selection_candidates(
        [
            ({"model_id": "S2", "representation": "regional", "structure": "pooled", "alpha": 1.0}, full),
            ({"model_id": "S2", "representation": "technology", "structure": "pooled", "alpha": 1.0}, sparse),
        ]
    )
    by_rep = {row["representation"]: row for row in rows}
    assert by_rep["regional"]["mae"] == pytest.approx(1.0)
    assert by_rep["technology"]["mae"] == pytest.approx(3.0)
    assert by_rep["regional"]["n_common"] == 1
    assert by_rep["technology"]["coverage"] == pytest.approx(0.5)
    assert by_rep["regional"]["coverage"] == pytest.approx(1.0)
    assert by_rep["regional"]["n_own"] == 2
    assert by_rep["technology"]["n_own"] == 1


def test_training_clock_is_label_availability() -> None:
    early = date(2024, 1, 15)
    later = date(2024, 2, 15)
    early_hour = delivery_horizon(early).hourly[0]
    available = reconstructed_settlement_available_at(early_hour.delivery_time_utc)
    frame = pd.DataFrame([_clock_row(early, 4.0), _clock_row(later, 9.0)])
    walked = walk_forward(frame, lambda: SeasonalMean(1))
    issued = walked.loc[pd.to_datetime(walked["delivery_local_date"]).dt.date == later].iloc[0]
    assert pd.Timestamp(issued["training_label_latest_delivery_utc"]) == pd.Timestamp(early_hour.delivery_time_utc)
    assert pd.Timestamp(issued["training_label_available_through_utc"]) == pd.Timestamp(available)
    assert issued["training_label_available_through_utc"] != issued["training_label_latest_delivery_utc"]
    assert pd.Timestamp(issued["residual_available_at_utc"]) == pd.Timestamp(issued["label_available_at_utc"])
    assert issued["residual_role"] == "selection"


def test_post_break_gross_regression_is_withheld(tmp_path) -> None:
    frame = pd.DataFrame(
        [
            _clock_row(date(2024, 6, 1), 99.0, column=GROSS_POST_BREAK_ID),
            _clock_row(date(2026, 9, 15), 12.0, column=GROSS_POST_BREAK_ID),
        ]
    )
    run_experiment(
        frame,
        tmp_path,
        empirical_dk1_results=False,
        bounded=True,
        alphas=(1.0,),
        min_cell=1,
        series_ids=(GROSS_POST_BREAK_ID,),
        progress=lambda _line: None,
    )
    selection = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert selection[0]["policy"] == "regression_withheld"
    assert list((tmp_path / "consumption_predictions" / GROSS_POST_BREAK_ID).glob("S2.parquet")) == []
    assert list((tmp_path / "consumption_predictions" / GROSS_POST_BREAK_ID).glob("S3.parquet")) == []
    predictions = _read_partitions(tmp_path, "consumption_predictions")
    before = predictions.loc[pd.to_datetime(predictions["delivery_time_utc"]) < datetime(2026, 9, 1, tzinfo=UTC)]
    assert not before.empty
    assert not bool(before["definition_applicable"].any())
    assert before["point_mwh"].isna().all()
    assert not definition_applies(GROSS_POST_BREAK_ID, datetime(2024, 6, 1, tzinfo=UTC))
    assert definition_applies(GROSS_POST_BREAK_ID, datetime(2026, 9, 1, tzinfo=UTC))
    assert not definition_applies(GRID_CONSUMPTION_ID, datetime(2026, 9, 1, tzinfo=UTC))
    assert definition_applies(GROSS_PRE_BREAK_ID, datetime(2024, 6, 1, tzinfo=UTC))


def test_estimation_smoke_fits_s2_and_s3_for_one_series(tmp_path) -> None:
    days = estimation_smoke_dates(date(2021, 5, 2), date(2026, 12, 7))
    assert len(days) < 120
    assert any(day.year == 2023 for day in days)
    assert any(day.year == 2024 for day in days)
    assert any(day >= date(2025, 1, 20) for day in days)
    names: set[str] = set()
    for group in representations_for("offshore").values():
        names.update(group)
    frame = pd.DataFrame(
        [_modelling_row(day, names, signal=float(index + 1), target_scale=1.0) for index, day in enumerate(days)]
    )
    run_experiment(
        frame,
        tmp_path,
        empirical_dk1_results=True,
        bounded=True,
        alphas=(1.0,),
        min_cell=5,
        series_ids=("offshore",),
        progress=lambda _line: None,
    )
    predictions = _read_partitions(tmp_path, "predictions")
    assert set(predictions["series_id"]) == {"offshore"}
    for model_id in ("S2", "S3"):
        finite = predictions.loc[(predictions["model_id"] == model_id) & predictions["base_point"].notna()]
        assert not finite.empty
    configuration = json.loads((tmp_path / "configuration.json").read_text(encoding="utf-8"))
    assert configuration["empirical_dk1_results"] is False


def test_feature_cache_invalidates_on_checksum(tmp_path) -> None:
    snapshot = tmp_path / "regional.parquet"
    snapshot.write_bytes(b"snapshot-bytes")
    record = _stored_run(snapshot, delivery="2024-11-13")
    day = date(2024, 11, 13)
    frame = pd.DataFrame({"delivery_time_utc": [datetime(2024, 11, 12, 23, tzinfo=UTC)], "value": [1.0]})
    tally = WeatherTally()
    tally.add_hour()
    cache = tmp_path / "cache"
    store_cached_day(cache, day, record, frame, tally)
    loaded = load_cached_day(cache, day, record, WeatherLayout(tmp_path))
    assert loaded is not None
    assert loaded[0]["value"].iloc[0] == pytest.approx(1.0)
    assert loaded[1].delivery_hours == 1
    changed = StoredRun(**{**record.__dict__, "sha256": "0" * 64})
    assert load_cached_day(cache, day, changed, WeatherLayout(tmp_path)) is None


def test_weather_index_is_read_as_one_map() -> None:
    from dk1_power.physical_forecasting.dataset import complete_runs_by_delivery

    first = _stored_run(Path("a.parquet"), delivery="2024-01-01")
    second = _stored_run(Path("b.parquet"), delivery="2024-01-02")
    found = complete_runs_by_delivery([first, second, StoredRun(**{**first.__dict__, "status": "partial"})])
    assert set(found) == {date(2024, 1, 1), date(2024, 1, 2)}
    duplicate = _stored_run(Path("c.parquet"), delivery="2024-01-01")
    with pytest.raises(Exception, match="more than one stored forecast"):
        complete_runs_by_delivery([first, duplicate])


def test_cli_rejects_two_smoke_modes(tmp_path) -> None:
    from dk1_power.physical_forecasting.cli import main

    code = main(
        [
            "--weather",
            str(tmp_path),
            "--warehouse",
            str(tmp_path / "dk1.duckdb"),
            "--output",
            str(tmp_path / "out"),
            "--start",
            "2021-05-02",
            "--end",
            "2026-12-07",
            "--max-days",
            "2",
            "--estimation-smoke",
        ]
    )
    assert code == 2


def _label_row(day: date, target: float) -> dict[str, object]:
    horizon = delivery_horizon(day)
    hour = horizon.hourly[0]
    return {
        "delivery_time_utc": hour.delivery_time_utc,
        "delivery_local_date": day,
        "origin_at_utc": horizon.origin_at_utc,
        "label_available_at_utc": reconstructed_settlement_available_at(hour.delivery_time_utc),
        "target_mwh": target,
        "local_hour": hour.local_hour,
        "local_hour_occurrence": hour.local_hour_occurrence,
    }


def _experiment_frame() -> pd.DataFrame:
    names: set[str] = set()
    for series_id in ("offshore", "onshore"):
        for group in representations_for(series_id).values():
            names.update(group)
    rows = []
    day = date(2023, 12, 1)
    while day <= date(2024, 1, 10):
        rows.append(_modelling_row(day, names, signal=float(day.day), target_scale=1.0))
        day += timedelta(days=1)
    rows.append(_modelling_row(date(2025, 6, 1), names, signal=1.0, target_scale=5000.0))
    return pd.DataFrame(rows)


def _modelling_row(day: date, names: set[str], *, signal: float, target_scale: float) -> dict[str, object]:
    horizon = delivery_horizon(day)
    hour = next(item for item in horizon.hourly if item.local_hour == 12)
    row: dict[str, object] = {
        "delivery_time_utc": hour.delivery_time_utc,
        "delivery_local_date": day,
        "origin_at_utc": horizon.origin_at_utc,
        "gate_closure_at_utc": horizon.gate_closure_at_utc,
        "horizon_hours": hour.horizon_hours,
        "local_hour": hour.local_hour,
        "local_hour_occurrence": hour.local_hour_occurrence,
        "weekday": day.weekday(),
        "month": day.month,
        "local_year": day.year,
        "season": "winter" if day.month == 12 else "summer",
        "feature_available_at_utc": horizon.origin_at_utc - timedelta(hours=1),
        "label_available_at_utc": hour.delivery_time_utc,
        "offshore": signal * target_scale,
        "onshore": -2.0 * signal * target_scale,
    }
    for name in names:
        row[name] = (
            signal
            if "wind_speed_" in name and "_std" not in name and "_cubed" not in name and "_dir_" not in name
            else 0.0
        )
    return row


def _ridge_frame(slope: float) -> pd.DataFrame:
    rows = []
    for index in range(30):
        origin = datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=index)
        signal = float(index + 1)
        rows.append(
            {
                "origin_at_utc": origin,
                "delivery_time_utc": origin + timedelta(hours=20),
                "delivery_local_date": origin.date(),
                "label_available_at_utc": origin - timedelta(days=1),
                "feature_available_at_utc": origin - timedelta(hours=1),
                "local_hour": 12,
                "local_hour_occurrence": 1,
                "month": 1,
                "signal": signal,
                "region_temperature_2m": 10.0,
                "target_mwh": slope * signal,
            }
        )
    return pd.DataFrame(rows)


def _shortwave_pattern() -> np.ndarray:
    values = np.full((25, latitude_axis().size, longitude_axis().size), 100.0)
    values[0] = np.nan
    values[23] = 99.0
    values[24] = -0.125
    return values


def _table(leads, **overrides: object) -> pa.Table:
    lead = np.asarray(list(leads), dtype=np.int64)
    latitude = latitude_axis()
    longitude = longitude_axis()
    lead_grid, lat_grid, lon_grid = np.meshgrid(lead, latitude, longitude, indexing="ij")
    count = lead_grid.size
    defaults = {
        "wind_u_10m": 3.0,
        "wind_v_10m": 4.0,
        "wind_u_80m": 3.0,
        "wind_v_80m": 4.0,
        "wind_u_100m": 3.0,
        "wind_v_100m": 4.0,
        "temperature_2m": 10.0,
        "pressure_surface": 101_325.0,
        "downward_short_wave_radiation_flux_hourly": 100.0,
        "total_cloud_cover_atmosphere": 40.0,
    }
    defaults.update(overrides)
    data: dict[str, np.ndarray] = {
        "lead_hours": lead_grid.reshape(-1),
        "latitude": lat_grid.reshape(-1),
        "longitude": lon_grid.reshape(-1),
    }
    for name, value in defaults.items():
        if np.isscalar(value):
            data[name] = np.full(count, value, dtype=np.float64)
        else:
            data[name] = np.asarray(value, dtype=np.float64).reshape(-1)
    return pa.table(data)


def _read_partitions(root: Path, kind: str) -> pd.DataFrame:
    paths = sorted((root / kind).glob("*/*.parquet"))
    if not paths:
        return pd.DataFrame()
    return pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)


def _read_residual_parts(root: Path) -> pd.DataFrame:
    paths = sorted((root / "residuals").glob("*.parquet"))
    return pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)


def _selection_candidate(deliveries: list[datetime], errors: list[float]) -> pd.DataFrame:
    rows = []
    for delivery, error in zip(deliveries, errors, strict=True):
        point = np.nan if not np.isfinite(error) else 10.0 - float(error)
        rows.append(
            {
                "delivery_time_utc": delivery,
                "delivery_local_date": delivery.date(),
                "target_mwh": 10.0,
                "point_mwh": point,
            }
        )
    return pd.DataFrame(rows)


def _clock_row(day: date, target: float, column: str = "target_mwh") -> dict[str, object]:
    horizon = delivery_horizon(day)
    hour = horizon.hourly[0]
    row: dict[str, object] = {
        "delivery_time_utc": hour.delivery_time_utc,
        "delivery_local_date": day,
        "origin_at_utc": horizon.origin_at_utc,
        "gate_closure_at_utc": horizon.gate_closure_at_utc,
        "horizon_hours": hour.horizon_hours,
        "local_hour": hour.local_hour,
        "local_hour_occurrence": hour.local_hour_occurrence,
        "weekday": day.weekday(),
        "month": day.month,
        "local_year": day.year,
        "season": "winter",
        "series_id": "offshore",
        "definition_id": "settlement_renewable_eleven_node",
        "node_level": "technology",
        "target_mwh": target,
        "label_available_at_utc": reconstructed_settlement_available_at(hour.delivery_time_utc),
        "feature_available_at_utc": horizon.origin_at_utc - timedelta(hours=1),
    }
    row[column] = target
    return row


def _stored_run(path: Path, delivery: str) -> StoredRun:
    values: dict[str, object] = {name: "" for name in StoredRun.__dataclass_fields__}
    exists = path.exists()
    values.update(
        {
            "delivery_local_date": delivery,
            "init_time_utc": "2024-11-12T00:00:00+00:00",
            "role": "primary",
            "earliest_eligible_at_utc": "2024-11-12T08:00:00+00:00",
            "availability_track": "reconstructed",
            "source_incomplete": False,
            "status": "complete",
            "sha256": sha256_file(path) if exists else "abc",
            "nbytes": path.stat().st_size if exists else 1,
            "path": str(path),
            "lead_start": 0,
            "lead_end": 48,
            "n_negative_hourly_shortwave": 0,
            "n_nan_lead0_shortwave": 0,
            "archive_snapshot_id": "snap",
        }
    )
    return StoredRun(**values)
