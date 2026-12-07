"""Data-quality checks and forecast availability safeguards.

Loss anomalies are field-scoped. They do not invalidate generation or price
observations, and they do not rescale the stored numbers. Expected historical
unavailability is recorded separately from unexpected missingness. Unknown
forecast availability stays unknown.

Classification regime labels use the boundaries observed in the Phase 1A
samples. Those samples do not establish the exact historical start of every
regime.
"""

from __future__ import annotations

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from dk1_power.data.coverage import classify_delivery
from dk1_power.data.errors import IneligibleFeatureError
from dk1_power.data.schemas import (
    DATASETS,
    FORECAST_DAY_AHEAD_SCHEDULE,
    FORECAST_PRE_GATE_ORIGIN,
)
from dk1_power.data.storage import Warehouse, ensure_utc
from dk1_power.data.timestamps import (
    DAYAHEAD_FIRST_QUARTER_UTC,
    ELSPOT_FINAL_HOUR_UTC,
    QUARTER,
    TimestampParseError,
    expected_utc_interval_starts,
    is_hour_start,
    is_quarter_start,
    parse_source_utc,
    timestamps_consistent,
    wall_time_in_copenhagen,
)

# Observed adjacent-day sample, not a proven universal start.
SOLAR_AND_COMMERCIAL_BOUNDARY = date(2020, 1, 1)
COMMERCIAL_SELF_CONSUMPTION_END_UTC = datetime(2026, 9, 1, tzinfo=UTC)
LOSS_SUSPICIOUS_LOCAL_START = date(2026, 11, 18)
TRANSMISSION_LOSS_METADATA_START = date(2008, 10, 1)
EXCHANGE_GB_NULL_THROUGH = datetime(2021, 1, 2, 23, tzinfo=UTC)
EXCHANGE_GB_NON_NULL_BY = datetime(2023, 12, 15, tzinfo=UTC)
NIGHT_SOLAR_HOURS = {0, 1, 2, 3}
NIGHT_SOLAR_SCREEN_MWH = 5.0

_FORECAST_COLUMNS = (
    "ForecastDayAhead",
    "ForecastIntraday",
    "Forecast5Hour",
    "Forecast1Hour",
    "ForecastCurrent",
)


@dataclass(frozen=True)
class PreGateDecision:
    column: str
    eligible: bool
    forecast_origin: str
    documented_schedule: str | None
    verified_availability: str
    issue_timestamp_field: str | None
    reason: str


@dataclass(frozen=True)
class Issue:
    dataset: str
    issue_type: str
    severity: str
    expectation: str
    scope: str
    affected_fields: str
    delivery_utc: datetime | None
    price_area: str | None
    message: str
    details: dict[str, Any]
    blocks_other_fields: bool = False


def pre_gate_decision(column: str) -> PreGateDecision:
    """Availability judgement for one Forecasts_Hour value column.

    ``TimestampUTC`` is the issue time of ``ForecastCurrent`` only. It is
    never treated as the issue time of another column. ``ForecastDayAhead``
    keeps the documented 18:00 D-1 schedule separate from verified
    availability, which remains unknown.
    """

    if column == "ForecastDayAhead":
        return PreGateDecision(
            column=column,
            eligible=False,
            forecast_origin=FORECAST_PRE_GATE_ORIGIN,
            documented_schedule=FORECAST_DAY_AHEAD_SCHEDULE,
            verified_availability="unknown",
            issue_timestamp_field=None,
            reason=(
                "ForecastDayAhead is not a valid feature at 11:00 Europe/Copenhagen on D-1. "
                "The documented publication schedule is 18:00 Europe/Copenhagen on D-1, after "
                "that origin and after day-ahead gate closure. The schedule is not a verified "
                "availability timestamp, and TimestampUTC dates ForecastCurrent only."
            ),
        )
    if column == "ForecastCurrent":
        return PreGateDecision(
            column=column,
            eligible=False,
            forecast_origin=FORECAST_PRE_GATE_ORIGIN,
            documented_schedule=None,
            verified_availability="TimestampUTC dates ForecastCurrent only",
            issue_timestamp_field="TimestampUTC",
            reason=(
                "ForecastCurrent is a near-delivery value. Its issue timestamp must not be "
                "copied onto ForecastDayAhead or the other forecast columns."
            ),
        )
    if column in {"ForecastIntraday", "Forecast5Hour", "Forecast1Hour"}:
        return PreGateDecision(
            column=column,
            eligible=False,
            forecast_origin=FORECAST_PRE_GATE_ORIGIN,
            documented_schedule=None,
            verified_availability="unknown",
            issue_timestamp_field=None,
            reason=(
                f"{column} has no issue timestamp. Historical availability at "
                "11:00 Europe/Copenhagen on D-1 is unknown, so the column is not a "
                "pre-gate feature."
            ),
        )
    raise IneligibleFeatureError(f"{column} is not a Forecasts_Hour value column")


def require_pre_gate_feature(column: str) -> None:
    decision = pre_gate_decision(column)
    if not decision.eligible:
        raise IneligibleFeatureError(decision.reason)


def forecast_availability(row: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-column availability. Issue time is attached to ForecastCurrent only."""

    current_issue = row.get("timestamp_utc")
    if current_issue is None:
        current_issue = row.get("TimestampUTC")
    availability: dict[str, dict[str, Any]] = {}
    for column in _FORECAST_COLUMNS:
        decision = pre_gate_decision(column)
        entry: dict[str, Any] = {
            "eligible_11h_d1": decision.eligible,
            "verified_availability": decision.verified_availability,
            "documented_schedule": decision.documented_schedule,
            "issue_timestamp_field": decision.issue_timestamp_field,
        }
        if column == "ForecastCurrent":
            entry["issued_at"] = current_issue
        else:
            entry["issued_at"] = None
        availability[column] = entry
    return availability


def regime_labels(hour_utc: datetime) -> dict[str, str]:
    """Sample-supported regime labels for one settlement hour.

    The 1 January 2020 label is the observed adjacent-day boundary. It is
    not a claim that every earlier hour belongs to a fully mapped regime.
    """

    instant = ensure_utc(hour_utc)
    local_day = wall_time_in_copenhagen(instant).date()
    if local_day < SOLAR_AND_COMMERCIAL_BOUNDARY:
        solar = "before_2020-01-01_observed_sample_boundary"
    else:
        solar = "on_or_after_2020-01-01_observed_sample_boundary"
    if instant >= COMMERCIAL_SELF_CONSUMPTION_END_UTC:
        self_consumption = "terminated_from_2026-09-01T00:00Z"
    else:
        self_consumption = "published_before_observed_termination"
    if instant >= COMMERCIAL_SELF_CONSUMPTION_END_UTC:
        datahub = "datahub_3_method_documented_from_2026-09-01"
    else:
        datahub = "before_documented_datahub_3_method_date"
    return {
        "derived_solar_regime": solar,
        "derived_self_consumption_regime": self_consumption,
        "derived_datahub_regime": datahub,
    }


def run_validation(
    warehouse: Warehouse,
    *,
    detected_at: datetime,
    as_of: datetime | None = None,
) -> list[Issue]:
    """Recompute the quality report from the local warehouse.

    When ingestion recorded a requested window, missing intervals are judged
    against that window. Days that were never requested are not reported as
    missing. Without a recorded window, the check stays inside the local
    dates that actually contain rows.
    """

    moment = detected_at if as_of is None else as_of
    issues: list[Issue] = []
    settlement_rows = warehouse.fetch_all("settlement_hour")
    settlement_windows = warehouse.recorded_windows("ProductionConsumptionSettlement")
    issues.extend(
        _settlement_issues(
            settlement_rows,
            include_gaps=not settlement_windows,
            as_of=moment,
        )
    )
    if settlement_windows:
        issues.extend(
            _window_gap_issues(
                "ProductionConsumptionSettlement",
                settlement_windows,
                settlement_rows,
                utc_column="hour_utc",
                as_of=moment,
                price_area=warehouse.settings.price_area,
            )
        )
    elspot_rows = warehouse.fetch_all("elspot_hour")
    issues.extend(
        _timestamp_issues(
            "Elspotprices",
            elspot_rows,
            utc_column="hour_utc",
            local_column="hour_dk",
            resolution="hour",
        )
    )
    elspot_windows = warehouse.recorded_windows("Elspotprices")
    if elspot_windows:
        issues.extend(
            _window_gap_issues(
                "Elspotprices",
                elspot_windows,
                elspot_rows,
                utc_column="hour_utc",
                as_of=moment,
                price_area=warehouse.settings.price_area,
            )
        )
    else:
        issues.extend(_price_gap_issues("Elspotprices", elspot_rows, "hour", as_of=moment))
    dayahead_rows = warehouse.fetch_all("dayahead_quarter")
    issues.extend(
        _timestamp_issues(
            "DayAheadPrices",
            dayahead_rows,
            utc_column="time_utc",
            local_column="time_dk",
            resolution="quarter",
        )
    )
    dayahead_windows = warehouse.recorded_windows("DayAheadPrices")
    if dayahead_windows:
        issues.extend(
            _window_gap_issues(
                "DayAheadPrices",
                dayahead_windows,
                dayahead_rows,
                utc_column="time_utc",
                as_of=moment,
                price_area=warehouse.settings.price_area,
            )
        )
    else:
        issues.extend(_price_gap_issues("DayAheadPrices", dayahead_rows, "quarter", as_of=moment))
    issues.extend(_forecast_issues(warehouse.fetch_all("forecast_hour")))
    issues.extend(_price_hour_issues(warehouse.fetch_all("price_hour_eur")))
    issues.extend(_manifest_schema_issues(warehouse))
    issues.extend(_transition_strays(warehouse))
    _persist(warehouse, issues, detected_at)
    return issues


def _settlement_issues(
    rows: list[dict[str, Any]],
    *,
    include_gaps: bool = True,
    as_of: datetime | None = None,
) -> list[Issue]:
    issues: list[Issue] = []
    if rows:
        issues.extend(_regime_notes())
    issues.extend(
        _timestamp_issues(
            "ProductionConsumptionSettlement",
            rows,
            utc_column="hour_utc",
            local_column="hour_dk",
            resolution="hour",
        )
    )
    issues.extend(_duplicate_issues("ProductionConsumptionSettlement", rows, ("hour_utc", "price_area")))
    if include_gaps:
        issues.extend(_settlement_gap_issues(rows, as_of=as_of))
    for row in rows:
        hour = ensure_utc(row["hour_utc"])
        area = row.get("price_area")
        area_text = None if area is None else str(area)
        issues.extend(_null_expectations(row, hour, area_text))
        issues.extend(_suspicious_settlement(row, hour, area_text))
        status = row.get("derived_accounting_status")
        if status == "discrepancy":
            issues.append(
                _issue(
                    dataset="ProductionConsumptionSettlement",
                    issue_type="accounting_discrepancy",
                    severity="warning",
                    expectation="not_applicable",
                    scope="interval",
                    affected_fields="gross_consumption_mwh",
                    delivery_utc=hour,
                    price_area=area_text,
                    message=(
                        "Published gross consumption differs from the reconstructed sum "
                        "by more than the source-accounting tolerance. The discrepancy "
                        "was not forced to zero."
                    ),
                    details={
                        "discrepancy_mwh": row.get("derived_accounting_discrepancy_mwh"),
                        "reconstructed_mwh": row.get("derived_accounting_sum_mwh"),
                        "missing_components": row.get("derived_missing_components"),
                    },
                )
            )
        elif status == "closed_with_omissions":
            issues.append(
                _issue(
                    dataset="ProductionConsumptionSettlement",
                    issue_type="omitted_null_addend",
                    severity="info",
                    expectation="not_applicable",
                    scope="interval",
                    affected_fields=str(row.get("derived_missing_components") or ""),
                    delivery_utc=hour,
                    price_area=area_text,
                    message=(
                        "Null addends were omitted. This is not evidence that the missing physical quantity was zero."
                    ),
                    details={"missing_components": row.get("derived_missing_components")},
                )
            )
    return issues


def _regime_notes() -> list[Issue]:
    notes = [
        (
            "solar_classification_change",
            "Solar size classes are zero in the 31 December 2019 sample and populated "
            "on 1 January 2020. That adjacent-day sample does not prove the exact "
            "historical start of the regime for every hour.",
        ),
        (
            "commercial_generation_classification_change",
            "Commercial power is null in the sampled 2019 days and non-null at local "
            "1 January 2020. Metadata dates the split at 2021. The exact start is not "
            "established beyond the observed sample.",
        ),
        (
            "commercial_self_consumption_terminated",
            "LocalPowerSelfConMWh is null from 2026-09-01 00:00 UTC in the audited "
            "extract. Gross consumption no longer includes it after that hour.",
        ),
        (
            "datahub_3_method_change",
            "DataHub 3.0 texts name 1 September, 17 September, 6 October and 7 October "
            "2026 for related events. They are not the same date. The observed "
            "self-consumption termination is 2026-09-01 00:00 UTC.",
        ),
        (
            "suspicious_loss_window",
            "Grid loss observations from local 18 November 2026 are suspicious. "
            "Original values are preserved and are not rescaled. A loss flag does "
            "not invalidate generation or price observations.",
        ),
    ]
    return [
        _issue(
            dataset="ProductionConsumptionSettlement",
            issue_type="known_classification_break",
            severity="info",
            expectation="not_applicable",
            scope="dataset",
            affected_fields=name,
            delivery_utc=None,
            price_area="DK1",
            message=message,
            details={"regime": name},
        )
        for name, message in notes
    ]


def _null_expectations(
    row: dict[str, Any],
    hour: datetime,
    area: str | None,
) -> list[Issue]:
    issues: list[Issue] = []
    local_day = wall_time_in_copenhagen(hour).date()
    checks = (
        (
            "commercial_power_mwh",
            "CommercialPowerMWh",
            "expected_historical" if local_day < SOLAR_AND_COMMERCIAL_BOUNDARY else "unexpected",
        ),
        (
            "grid_loss_distribution_mwh",
            "GridLossDistributionMWh",
            "expected_historical" if local_day < SOLAR_AND_COMMERCIAL_BOUNDARY else "unexpected",
        ),
        (
            "grid_loss_interconnectors_mwh",
            "GridLossInterconnectorsMWh",
            "expected_historical" if local_day < SOLAR_AND_COMMERCIAL_BOUNDARY else "unexpected",
        ),
        (
            "local_power_self_con_mwh",
            "LocalPowerSelfConMWh",
            "expected_historical" if hour >= COMMERCIAL_SELF_CONSUMPTION_END_UTC else "unexpected",
        ),
    )
    for analytical, source, expectation in checks:
        if row.get(analytical) is not None:
            continue
        issues.append(
            _issue(
                dataset="ProductionConsumptionSettlement",
                issue_type=(
                    "expected_historical_unavailability" if expectation == "expected_historical" else "missing_value"
                ),
                severity="info" if expectation == "expected_historical" else "warning",
                expectation=expectation,
                scope="field",
                affected_fields=analytical,
                delivery_utc=hour,
                price_area=area,
                message=(f"{source} is null. Classification: {expectation}. A null was not replaced with zero."),
                details={"source_field": source, "boundary_evidence": "phase_1a_samples"},
            )
        )
    if row.get("exchange_gb_mwh") is None:
        if hour <= EXCHANGE_GB_NULL_THROUGH:
            expectation = "expected_historical"
        elif hour < EXCHANGE_GB_NON_NULL_BY:
            expectation = "unknown"
        else:
            expectation = "unknown"
        issues.append(
            _issue(
                dataset="ProductionConsumptionSettlement",
                issue_type=(
                    "expected_historical_unavailability"
                    if expectation == "expected_historical"
                    else "unknown_availability"
                ),
                severity="info",
                expectation=expectation,
                scope="field",
                affected_fields="exchange_gb_mwh",
                delivery_utc=hour,
                price_area=area,
                message=(
                    "ExchangeGB_MWh is null. The audited extract is null through at least "
                    "2 January 2021 and non-null by 15 December 2023. The first non-null "
                    "hour was not located, so later nulls stay unknown rather than unexpected."
                ),
                details={"source_field": "ExchangeGB_MWh"},
            )
        )
    return issues


def _suspicious_settlement(
    row: dict[str, Any],
    hour: datetime,
    area: str | None,
) -> list[Issue]:
    issues: list[Issue] = []
    local = wall_time_in_copenhagen(hour)
    gross = row.get("gross_consumption_mwh")
    transmission = row.get("grid_loss_transmission_mwh")
    if transmission is not None and gross is not None and float(transmission) > float(gross):
        issues.append(
            _loss_issue(
                hour,
                area,
                "grid_loss_transmission_mwh",
                "suspicious_physical_value",
                "GridLossTransmissionMWh exceeds GrossConsumptionMWh. The original "
                "value is preserved. This flag does not invalidate generation or prices.",
                {"transmission_mwh": transmission, "gross_mwh": gross},
            )
        )
    if local.date() >= LOSS_SUSPICIOUS_LOCAL_START:
        for field in ("grid_loss_transmission_mwh", "grid_loss_distribution_mwh"):
            if row.get(field) is None:
                continue
            issues.append(
                _loss_issue(
                    hour,
                    area,
                    field,
                    "suspicious_loss",
                    "Loss observation is inside the suspicious window that begins on "
                    "local 18 November 2026. The published value was not rescaled.",
                    {"local_date": local.date().isoformat(), "value_mwh": row.get(field)},
                )
            )
    if transmission is not None and float(transmission) == 0.0 and local.date() < TRANSMISSION_LOSS_METADATA_START:
        issues.append(
            _loss_issue(
                hour,
                area,
                "grid_loss_transmission_mwh",
                "transmission_loss_zero_documented_as_null",
                "Metadata says a transmission-loss zero before the loss series exists "
                "should be read as null. The stored zero was not rewritten.",
                {"value_mwh": transmission},
            )
        )
    solar_self = row.get("solar_power_self_con_mwh")
    if solar_self is not None and float(solar_self) < 0:
        issues.append(
            _issue(
                dataset="ProductionConsumptionSettlement",
                issue_type="suspicious_physical_value",
                severity="warning",
                expectation="not_applicable",
                scope="field",
                affected_fields="solar_power_self_con_mwh",
                delivery_utc=hour,
                price_area=area,
                message=("SolarPowerSelfConMWh is negative. The validation rule says >= 0. The stored value was kept."),
                details={"value_mwh": solar_self},
            )
        )
    if solar_self is not None and local.hour in NIGHT_SOLAR_HOURS and float(solar_self) > NIGHT_SOLAR_SCREEN_MWH:
        issues.append(
            _issue(
                dataset="ProductionConsumptionSettlement",
                issue_type="suspicious_physical_value",
                severity="warning",
                expectation="not_applicable",
                scope="field",
                affected_fields="solar_power_self_con_mwh",
                delivery_utc=hour,
                price_area=area,
                message=(
                    "Night-time solar self-consumption exceeds the engineering screen of "
                    f"{NIGHT_SOLAR_SCREEN_MWH} MWh. The value was preserved. The screen is "
                    "not an Energinet rule."
                ),
                details={"value_mwh": solar_self, "local_hour": local.hour},
            )
        )
    central = row.get("central_power_mwh")
    if central is not None and float(central) < 0:
        issues.append(
            _issue(
                dataset="ProductionConsumptionSettlement",
                issue_type="suspicious_physical_value",
                severity="warning",
                expectation="not_applicable",
                scope="field",
                affected_fields="central_power_mwh",
                delivery_utc=hour,
                price_area=area,
                message="CentralPowerMWh is negative. The stored value was kept.",
                details={"value_mwh": central},
            )
        )
    return issues


def _loss_issue(
    hour: datetime,
    area: str | None,
    field: str,
    issue_type: str,
    message: str,
    details: dict[str, Any],
) -> Issue:
    return _issue(
        dataset="ProductionConsumptionSettlement",
        issue_type=issue_type,
        severity="warning",
        expectation="not_applicable",
        scope="field",
        affected_fields=field,
        delivery_utc=hour,
        price_area=area,
        message=message,
        details=details,
        blocks_other_fields=False,
    )


def _forecast_issues(rows: list[dict[str, Any]]) -> list[Issue]:
    issues: list[Issue] = []
    if rows:
        decision = pre_gate_decision("ForecastDayAhead")
        issues.append(
            _issue(
                dataset="Forecasts_Hour",
                issue_type="forecast_availability",
                severity="info",
                expectation="unknown",
                scope="dataset",
                affected_fields="forecast_day_ahead",
                delivery_utc=None,
                price_area="DK1",
                message=decision.reason,
                details={
                    "eligible_11h_d1": False,
                    "documented_schedule": decision.documented_schedule,
                    "verified_availability": "unknown",
                    "issue_timestamp_applies_to": "ForecastCurrent",
                },
            )
        )
    issues.extend(
        _timestamp_issues(
            "Forecasts_Hour",
            rows,
            utc_column="hour_utc",
            local_column="hour_dk",
            resolution="hour",
        )
    )
    issues.extend(
        _duplicate_issues(
            "Forecasts_Hour",
            rows,
            ("hour_utc", "price_area", "forecast_type"),
        )
    )
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_type[str(row.get("forecast_type"))].append(row)
        for analytical, source in (
            ("forecast_day_ahead", "ForecastDayAhead"),
            ("forecast_intraday", "ForecastIntraday"),
            ("forecast_5_hour", "Forecast5Hour"),
            ("forecast_1_hour", "Forecast1Hour"),
            ("forecast_current", "ForecastCurrent"),
        ):
            value = row.get(analytical)
            if value is None or float(value) != 0.0:
                continue
            issues.append(
                _issue(
                    dataset="Forecasts_Hour",
                    issue_type="forecast_non_positive_stored_value",
                    severity="info",
                    expectation="not_applicable",
                    scope="field",
                    affected_fields=analytical,
                    delivery_utc=ensure_utc(row["hour_utc"]),
                    price_area=None if row.get("price_area") is None else str(row["price_area"]),
                    message=(
                        f"{source} is 0. The metadata rule is > 0. The stored zero was kept "
                        "and was not treated as a missing forecast."
                    ),
                    details={"source_field": source, "forecast_type": row.get("forecast_type")},
                )
            )
    for forecast_type, typed in by_type.items():
        issues.extend(
            _gap_issues(
                "Forecasts_Hour",
                typed,
                utc_column="hour_utc",
                step=timedelta(hours=1),
                domain=lambda _instant: True,
                expectation="unknown",
                severity="info",
                extra={"forecast_type": forecast_type},
            )
        )
    for row in rows:
        raw_issue = row.get("timestamp_utc")
        if raw_issue is None:
            continue
        try:
            parsed = parse_source_utc(str(raw_issue))
        except TimestampParseError:
            issues.append(
                _issue(
                    dataset="Forecasts_Hour",
                    issue_type="invalid_timestamp",
                    severity="warning",
                    expectation="not_applicable",
                    scope="field",
                    affected_fields="timestamp_utc",
                    delivery_utc=ensure_utc(row["hour_utc"]),
                    price_area=None if row.get("price_area") is None else str(row["price_area"]),
                    message="TimestampUTC could not be parsed. It was not copied onto another column.",
                    details={},
                )
            )
            continue
        issued = row.get("forecast_current_issued_at")
        if issued is not None and ensure_utc(issued) != parsed:
            issues.append(
                _issue(
                    dataset="Forecasts_Hour",
                    issue_type="inconsistent_utc_local",
                    severity="warning",
                    expectation="not_applicable",
                    scope="field",
                    affected_fields="timestamp_utc",
                    delivery_utc=ensure_utc(row["hour_utc"]),
                    price_area=None if row.get("price_area") is None else str(row["price_area"]),
                    message="forecast_current_issued_at does not match TimestampUTC.",
                    details={},
                )
            )
    return issues


def _price_hour_issues(rows: list[dict[str, Any]]) -> list[Issue]:
    issues: list[Issue] = []
    for row in rows:
        if row.get("completeness") == "complete":
            continue
        issues.append(
            _issue(
                dataset="price_hour_eur",
                issue_type="incomplete_quarter_hour"
                if row.get("source_dataset") == "DayAheadPrices"
                else "missing_value",
                severity="warning",
                expectation="unexpected",
                scope="interval",
                affected_fields="price_eur",
                delivery_utc=ensure_utc(row["hour_utc"]),
                price_area=None if row.get("price_area") is None else str(row["price_area"]),
                message=(
                    "Derived hourly price is missing. No price was interpolated. "
                    f"Flags: {row.get('quality_flag') or row.get('completeness')}."
                ),
                details={
                    "completeness": row.get("completeness"),
                    "quality_flag": row.get("quality_flag"),
                    "quarter_count": row.get("quarter_count"),
                    "source_dataset": row.get("source_dataset"),
                },
            )
        )
    return issues


def _transition_strays(warehouse: Warehouse) -> list[Issue]:
    issues: list[Issue] = []
    for row in warehouse.fetch_all("elspot_hour"):
        hour = ensure_utc(row["hour_utc"])
        if hour <= ELSPOT_FINAL_HOUR_UTC:
            continue
        issues.append(
            _issue(
                dataset="Elspotprices",
                issue_type="price_outside_transition",
                severity="warning",
                expectation="unexpected",
                scope="interval",
                affected_fields="spot_price_eur",
                delivery_utc=hour,
                price_area=str(row["price_area"]),
                message=(
                    "Elspot hour is after the DK1 final hour at 2025-09-30 21:00 UTC. "
                    "It was not used in price_hour_eur."
                ),
                details={},
            )
        )
    for row in warehouse.fetch_all("dayahead_quarter"):
        instant = ensure_utc(row["time_utc"])
        if instant >= DAYAHEAD_FIRST_QUARTER_UTC:
            continue
        issues.append(
            _issue(
                dataset="DayAheadPrices",
                issue_type="price_outside_transition",
                severity="warning",
                expectation="unexpected",
                scope="interval",
                affected_fields="day_ahead_price_eur",
                delivery_utc=instant,
                price_area=str(row["price_area"]),
                message=(
                    "Day-ahead quarter is before the DK1 first quarter at "
                    "2025-09-30 22:00 UTC. It was not used in price_hour_eur."
                ),
                details={},
            )
        )
    return issues


def _timestamp_issues(
    dataset: str,
    rows: list[dict[str, Any]],
    *,
    utc_column: str,
    local_column: str,
    resolution: str,
) -> list[Issue]:
    issues: list[Issue] = []
    for row in rows:
        raw_utc = row.get(utc_column)
        try:
            instant = ensure_utc(raw_utc)
        except (TypeError, ValueError):
            issues.append(
                _issue(
                    dataset=dataset,
                    issue_type="invalid_timestamp",
                    severity="error",
                    expectation="not_applicable",
                    scope="interval",
                    affected_fields=utc_column,
                    delivery_utc=None,
                    price_area=_area(row),
                    message=f"{utc_column} could not be read as a UTC instant.",
                    details={},
                )
            )
            continue
        aligned = is_hour_start(instant) if resolution == "hour" else is_quarter_start(instant)
        if not aligned:
            issues.append(
                _issue(
                    dataset=dataset,
                    issue_type="invalid_interval_alignment",
                    severity="error",
                    expectation="unexpected",
                    scope="interval",
                    affected_fields=utc_column,
                    delivery_utc=instant,
                    price_area=_area(row),
                    message=f"{utc_column} is not aligned to the dataset resolution.",
                    details={"resolution": resolution},
                )
            )
        local_value = row.get(local_column)
        if local_value is None:
            continue
        iso = instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        if not timestamps_consistent(iso, str(local_value)):
            issues.append(
                _issue(
                    dataset=dataset,
                    issue_type="inconsistent_utc_local",
                    severity="error",
                    expectation="unexpected",
                    scope="interval",
                    affected_fields=f"{utc_column},{local_column}",
                    delivery_utc=instant,
                    price_area=_area(row),
                    message=(
                        "Danish local timestamp does not match the UTC instant converted "
                        "to Europe/Copenhagen. The row was not dropped."
                    ),
                    details={"local_value": str(local_value)},
                )
            )
    return issues


def _duplicate_issues(
    dataset: str,
    rows: list[dict[str, Any]],
    keys: tuple[str, ...],
) -> list[Issue]:
    grouped: dict[tuple[Any, ...], int] = defaultdict(int)
    for row in rows:
        grouped[tuple(row.get(key) for key in keys)] += 1
    issues: list[Issue] = []
    for key, count in grouped.items():
        if count < 2:
            continue
        delivery = key[0] if isinstance(key[0], datetime) else None
        issues.append(
            _issue(
                dataset=dataset,
                issue_type="duplicate_key",
                severity="error",
                expectation="unexpected",
                scope="interval",
                affected_fields=",".join(keys),
                delivery_utc=None if delivery is None else ensure_utc(delivery),
                price_area=str(key[1]) if len(key) > 1 else None,
                message=f"Source key {key} occurs {count} times.",
                details={"count": count},
            )
        )
    return issues


def _settlement_gap_issues(rows: list[dict[str, Any]], *, as_of: datetime | None) -> list[Issue]:
    return _gap_issues(
        "ProductionConsumptionSettlement",
        rows,
        utc_column="hour_utc",
        step=timedelta(hours=1),
        domain=lambda _instant: True,
        expectation="unexpected",
        severity="error",
        as_of=as_of,
    )


def _price_gap_issues(
    dataset: str, rows: list[dict[str, Any]], resolution: str, *, as_of: datetime | None
) -> list[Issue]:
    if resolution == "hour":
        step = timedelta(hours=1)
        column = "hour_utc"

        def domain(instant: datetime) -> bool:
            return instant <= ELSPOT_FINAL_HOUR_UTC
    else:
        step = QUARTER
        column = "time_utc"

        def domain(instant: datetime) -> bool:
            return instant >= DAYAHEAD_FIRST_QUARTER_UTC

    return _gap_issues(
        dataset,
        rows,
        utc_column=column,
        step=step,
        domain=domain,
        expectation="unexpected",
        severity="error",
        as_of=as_of,
    )


def _gap_issues(
    dataset: str,
    rows: list[dict[str, Any]],
    *,
    utc_column: str,
    step: timedelta,
    domain: Any,
    expectation: str,
    severity: str,
    extra: dict[str, Any] | None = None,
    as_of: datetime | None = None,
) -> list[Issue]:
    if not rows:
        return []
    instants = [ensure_utc(row[utc_column]) for row in rows]
    observed = set(instants)
    local_days = {wall_time_in_copenhagen(instant).date() for instant in instants}
    first_day = min(local_days)
    last_day = max(local_days)
    cursor = first_day
    issues: list[Issue] = []
    while cursor <= last_day:
        for expected in expected_utc_interval_starts(cursor, step):
            if expected in observed or not domain(expected):
                continue
            issue_expectation = expectation
            issue_severity = severity
            issue_message = (
                f"A delivery interval inside the observed local-date span is absent. Expectation: {expectation}."
            )
            if as_of is not None and expectation == "unexpected":
                kind = classify_delivery(dataset, expected, as_of)
                if kind == "outside_lifetime":
                    continue
                if kind != "required":
                    issue_expectation = "expected_unpublished"
                    issue_severity = "info"
                    issue_message = (
                        "A delivery interval inside the observed local-date span is absent. "
                        f"It is {kind.replace('_', ' ')} and is not an unexpected historical gap."
                    )
            details = {"local_date": cursor.isoformat()}
            if extra:
                details.update(extra)
            issues.append(
                _issue(
                    dataset=dataset,
                    issue_type="missing_delivery_interval",
                    severity=issue_severity,
                    expectation=issue_expectation,
                    scope="interval",
                    affected_fields=utc_column,
                    delivery_utc=expected,
                    price_area="DK1",
                    message=issue_message,
                    details=details,
                )
            )
        cursor += timedelta(days=1)
    return issues


def _window_gap_issues(
    dataset: str,
    windows: list[tuple[date, date]],
    rows: list[dict[str, Any]],
    *,
    utc_column: str,
    as_of: datetime,
    price_area: str,
) -> list[Issue]:
    """Missing intervals inside requested windows, including empty boundary days."""

    spec = DATASETS[dataset]
    observed = {
        ensure_utc(row[utc_column])
        for row in rows
        if row.get(utc_column) is not None and str(row.get("price_area")) == price_area
    }
    step = timedelta(minutes=spec.step_minutes)
    required: list[datetime] = []
    unpublished: list[tuple[datetime, str]] = []
    seen_required: set[datetime] = set()
    seen_soft: set[datetime] = set()
    for start, end in windows:
        day = start
        while day < end:
            for instant in expected_utc_interval_starts(day, step):
                if instant in observed:
                    continue
                kind = classify_delivery(dataset, instant, as_of)
                if kind == "required" and instant not in seen_required:
                    seen_required.add(instant)
                    required.append(instant)
                elif kind in {"publication_delay", "future_unpublished"} and instant not in seen_soft:
                    seen_soft.add(instant)
                    unpublished.append((instant, kind))
            day += timedelta(days=1)
    issues: list[Issue] = []
    for instant in required:
        issues.append(
            _issue(
                dataset=dataset,
                issue_type="missing_delivery_interval",
                severity="error",
                expectation="unexpected",
                scope="interval",
                affected_fields=utc_column,
                delivery_utc=instant,
                price_area=price_area,
                message=(
                    "A required delivery interval in the requested Danish-local window is absent, "
                    "including when the whole boundary day is missing."
                ),
                details={"requirement": "required"},
            )
        )
    for instant, kind in unpublished:
        issues.append(
            _issue(
                dataset=dataset,
                issue_type="missing_delivery_interval",
                severity="info",
                expectation="expected_unpublished",
                scope="interval",
                affected_fields=utc_column,
                delivery_utc=instant,
                price_area=price_area,
                message=(
                    "A delivery interval in the requested window is absent because publication "
                    f"is not expected yet ({kind.replace('_', ' ')})."
                ),
                details={"requirement": kind},
            )
        )
    return issues


def _manifest_schema_issues(warehouse: Warehouse) -> list[Issue]:
    issues: list[Issue] = []
    for dataset in (
        "ProductionConsumptionSettlement",
        "Elspotprices",
        "DayAheadPrices",
        "Forecasts_Hour",
    ):
        for snapshot in warehouse.complete_snapshots(dataset):
            extra = snapshot.manifest.extra_columns
            if not extra:
                continue
            issues.append(
                _issue(
                    dataset=dataset,
                    issue_type="unexpected_schema",
                    severity="warning",
                    expectation="unexpected",
                    scope="batch",
                    affected_fields=",".join(extra),
                    delivery_utc=None,
                    price_area="DK1",
                    message=(
                        "Metadata or records contained columns outside the verified contract. "
                        "They were kept in the raw snapshot and were not used as invented fields."
                    ),
                    details={"batch_id": snapshot.manifest.batch_id, "columns": extra},
                )
            )
    return issues


def _persist(warehouse: Warehouse, issues: list[Issue], detected_at: datetime) -> None:
    payload = [
        {
            "issue_id": str(uuid.uuid4()),
            "detected_at": detected_at,
            "dataset": issue.dataset,
            "issue_type": issue.issue_type,
            "severity": issue.severity,
            "expectation": issue.expectation,
            "scope": issue.scope,
            "affected_fields": issue.affected_fields,
            "delivery_utc": issue.delivery_utc,
            "price_area": issue.price_area,
            "message": issue.message,
            "details_json": json.dumps(issue.details, sort_keys=True, default=str),
            "blocks_other_fields": issue.blocks_other_fields,
        }
        for issue in issues
    ]
    warehouse.replace_quality_issues(payload)


def _issue(
    *,
    dataset: str,
    issue_type: str,
    severity: str,
    expectation: str,
    scope: str,
    affected_fields: str,
    delivery_utc: datetime | None,
    price_area: str | None,
    message: str,
    details: dict[str, Any],
    blocks_other_fields: bool = False,
) -> Issue:
    return Issue(
        dataset=dataset,
        issue_type=issue_type,
        severity=severity,
        expectation=expectation,
        scope=scope,
        affected_fields=affected_fields,
        delivery_utc=delivery_utc,
        price_area=price_area,
        message=message,
        details=details,
        blocks_other_fields=blocks_other_fields,
    )


def _area(row: dict[str, Any]) -> str | None:
    value = row.get("price_area")
    if value is None:
        return None
    return str(value)
