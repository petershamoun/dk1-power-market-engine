"""Quality flags and forecast availability safeguards."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from dk1_power.data.errors import IneligibleFeatureError
from dk1_power.data.quality import (
    forecast_availability,
    pre_gate_decision,
    regime_labels,
    require_pre_gate_feature,
    run_validation,
)
from dk1_power.data.schemas import spec_for
from dk1_power.data.storage import Provenance, Warehouse
from dk1_power.data.transforms import run_transform
from tests.fixtures.synthetic import settlement_day, settlement_record

PROVENANCE = Provenance(
    batch_id="q",
    retrieved_at=datetime(2026, 12, 7, tzinfo=UTC),
    metadata_hash="q",
    metadata_last_update=None,
)


def test_forecast_day_ahead_is_rejected_for_the_pre_gate_model() -> None:
    decision = pre_gate_decision("ForecastDayAhead")
    assert decision.eligible is False
    assert decision.documented_schedule == "18:00 Europe/Copenhagen on D-1"
    assert decision.verified_availability == "unknown"
    assert decision.issue_timestamp_field is None
    with pytest.raises(IneligibleFeatureError, match="11:00"):
        require_pre_gate_feature("ForecastDayAhead")


def test_forecast_current_timestamp_is_not_assigned_elsewhere() -> None:
    availability = forecast_availability(
        {"timestamp_utc": "2026-12-07T00:55:22", "TimestampUTC": "2026-12-07T00:55:22"}
    )
    assert availability["ForecastCurrent"]["issued_at"] == "2026-12-07T00:55:22"
    assert availability["ForecastDayAhead"]["issued_at"] is None
    assert availability["ForecastIntraday"]["verified_availability"] == "unknown"
    assert availability["Forecast5Hour"]["eligible_11h_d1"] is False
    assert availability["Forecast1Hour"]["issue_timestamp_field"] is None


def test_regime_labels_do_not_claim_an_exact_universal_start() -> None:
    before = regime_labels(datetime(2019, 12, 31, 12, tzinfo=UTC))
    after = regime_labels(datetime(2019, 12, 31, 23, tzinfo=UTC))
    terminated = regime_labels(datetime(2026, 9, 1, tzinfo=UTC))
    assert "observed_sample_boundary" in before["derived_solar_regime"]
    assert before["derived_solar_regime"].startswith("before_")
    assert after["derived_solar_regime"].startswith("on_or_after_")
    assert terminated["derived_self_consumption_regime"].startswith("terminated_")
    assert "2026-09-01" in terminated["derived_datahub_regime"]


def test_loss_flag_preserves_values_and_does_not_block_generation(settings) -> None:
    instant = datetime(2026, 11, 21, 12, tzinfo=UTC)
    overrides = {"GridLossTransmissionMWh": 49000.9, "GridLossDistributionMWh": 65.3}
    record = settlement_record(instant, addend=10.0, overrides=overrides)
    spec = spec_for("ProductionConsumptionSettlement")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [record], PROVENANCE)
        run_transform(warehouse, settings, built_at=datetime(2026, 12, 7, tzinfo=UTC))
        issues = run_validation(warehouse, detected_at=datetime(2026, 12, 7, tzinfo=UTC))
        row = warehouse.fetch_all("settlement_hour")[0]
    assert row["grid_loss_transmission_mwh"] == 49000.9
    assert row["central_power_mwh"] == 10.0
    loss_issues = [issue for issue in issues if issue.issue_type in {"suspicious_loss", "suspicious_physical_value"}]
    assert loss_issues
    assert all(issue.blocks_other_fields is False for issue in loss_issues)
    assert all("central_power" not in issue.affected_fields for issue in loss_issues)
    assert any(issue.affected_fields == "grid_loss_transmission_mwh" for issue in loss_issues)


def test_ordinary_loss_before_the_window_is_not_date_flagged(settings) -> None:
    instant = datetime(2026, 11, 17, 12, tzinfo=UTC)
    record = settlement_record(
        instant,
        addend=10.0,
        overrides={"GridLossTransmissionMWh": 80.0, "GridLossDistributionMWh": 20.0},
    )
    spec = spec_for("ProductionConsumptionSettlement")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [record], PROVENANCE)
        issues = run_validation(warehouse, detected_at=datetime(2026, 12, 7, tzinfo=UTC))
    assert not any(issue.issue_type == "suspicious_loss" for issue in issues)


def test_zero_transmission_loss_is_flagged_and_kept(settings) -> None:
    instant = datetime(2005, 1, 1, 12, tzinfo=UTC)
    record = settlement_record(instant, overrides={"GridLossTransmissionMWh": 0.0})
    spec = spec_for("ProductionConsumptionSettlement")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [record], PROVENANCE)
        issues = run_validation(warehouse, detected_at=datetime(2026, 12, 7, tzinfo=UTC))
        stored = warehouse.fetch_all("settlement_hour")[0]["grid_loss_transmission_mwh"]
    assert stored == 0.0
    assert any(issue.issue_type == "transmission_loss_zero_documented_as_null" for issue in issues)


def test_missing_hour_inside_a_complete_day(settings) -> None:
    records = settlement_day(datetime(2024, 6, 15, tzinfo=UTC).date())
    assert len(records) == 24
    removed = records.pop(3)
    spec = spec_for("ProductionConsumptionSettlement")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, records, PROVENANCE)
        issues = run_validation(warehouse, detected_at=datetime(2026, 12, 7, tzinfo=UTC))
    missing = [issue for issue in issues if issue.issue_type == "missing_delivery_interval"]
    assert len(missing) == 1
    assert missing[0].expectation == "unexpected"
    assert removed["HourUTC"].startswith("2024-06-15") or removed["HourUTC"].startswith("2024-06-14")


def test_expected_null_is_not_labelled_unexpected(settings) -> None:
    record = settlement_record(
        datetime(2019, 6, 15, 10, tzinfo=UTC),
        overrides={"CommercialPowerMWh": None, "ExchangeGB_MWh": None},
    )
    spec = spec_for("ProductionConsumptionSettlement")
    with Warehouse(settings) as warehouse:
        warehouse.promote(spec, [record], PROVENANCE)
        issues = run_validation(warehouse, detected_at=datetime(2026, 12, 7, tzinfo=UTC))
    commercial = [
        issue for issue in issues if issue.affected_fields == "commercial_power_mwh" and issue.delivery_utc is not None
    ]
    exchange = [issue for issue in issues if issue.affected_fields == "exchange_gb_mwh"]
    assert commercial
    assert all(issue.expectation == "expected_historical" for issue in commercial)
    assert exchange
    assert all(issue.expectation == "expected_historical" for issue in exchange)
